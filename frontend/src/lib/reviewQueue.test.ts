/**
 * Unit tests for the reviewer keyboard loop (Y / N / Space / U / A).
 *
 * These guard the most regression-sensitive behavior in the app during the
 * App.tsx architecture split: a reviewer walks thousands of detections through
 * these transitions, and a silent off-by-one or a lost undo entry corrupts the
 * research record. No backend and no browser required.
 */

import { describe, expect, it } from "vitest";
import type { Feature } from "geojson";
import type { DecisionMap, HistoryEntry, QueueRow } from "../types";
import {
  HISTORY_CAP,
  historyEntryFor,
  lastHistoryEntry,
  nextUndecided,
  popHistory,
  popHistoryMatching,
  pushHistory,
  remainingUndecidedIds,
  retainDecisionsFor,
  rowFromFeature,
  sortQueueRows,
  visibleQueueRows,
  withBatchDecision,
  withDecision,
  withoutDecisions,
} from "./reviewQueue";

/** Build a queue row with sensible defaults; override only what a test cares about. */
function row(id: number, over: Partial<QueueRow> = {}): QueueRow {
  return { id, lat: 42.25, lng: -83.7, confidence: 0.5, area_m2: 100, model: "sam3", ...over };
}

const queue = [row(1), row(2), row(3), row(4)];

describe("rowFromFeature", () => {
  it("coerces API property strings into numbers", () => {
    const f = {
      type: "Feature",
      geometry: null,
      properties: { id: "12", lat: "42.65", lng: "-84.2", confidence: "0.42", area_m2: "88", model: "sam3" },
    } as unknown as Feature;
    expect(rowFromFeature(f)).toEqual({
      id: 12,
      lat: 42.65,
      lng: -84.2,
      confidence: 0.42,
      area_m2: 88,
      model: "sam3",
    });
  });

  it("keeps null confidence/area distinct from zero", () => {
    const f = {
      type: "Feature",
      geometry: null,
      properties: { id: 5, lat: 1, lng: 2, confidence: null, area_m2: null },
    } as unknown as Feature;
    const r = rowFromFeature(f);
    expect(r.confidence).toBeNull();
    expect(r.area_m2).toBeNull();
    expect(r.model).toBe("");
  });
});

describe("sortQueueRows", () => {
  it("puts lowest confidence first and breaks ties on id", () => {
    const rows = [row(3, { confidence: 0.9 }), row(1, { confidence: 0.2 }), row(2, { confidence: 0.2 })];
    expect(sortQueueRows(rows, "confidence").map((r) => r.id)).toEqual([1, 2, 3]);
  });

  it("treats missing confidence as most-confident so it sorts last", () => {
    const rows = [row(1, { confidence: null }), row(2, { confidence: 0.3 })];
    expect(sortQueueRows(rows, "confidence").map((r) => r.id)).toEqual([2, 1]);
  });

  it("puts largest area first", () => {
    const rows = [row(1, { area_m2: 10 }), row(2, { area_m2: 500 }), row(3, { area_m2: null })];
    expect(sortQueueRows(rows, "area").map((r) => r.id)).toEqual([2, 1, 3]);
  });

  it("does not mutate the input array", () => {
    const rows = [row(2), row(1)];
    const before = [...rows];
    sortQueueRows(rows, "id");
    expect(rows).toEqual(before);
  });
});

describe("nextUndecided — focus advancement", () => {
  it("advances to the next undecided row", () => {
    expect(nextUndecided(queue, 1, { 1: "confirmed" })).toBe(1);
  });

  it("skips over already-decided rows", () => {
    const decisions: DecisionMap = { 2: "confirmed", 3: "rejected" };
    expect(nextUndecided(queue, 1, decisions)).toBe(3);
  });

  it("wraps to an earlier skipped row when nothing undecided remains ahead", () => {
    // Row 1 (index 0) was skipped; everything after it is decided.
    const decisions: DecisionMap = { 2: "confirmed", 3: "confirmed", 4: "confirmed" };
    expect(nextUndecided(queue, 2, decisions)).toBe(0);
  });

  it("clamps to the last row when every row is decided", () => {
    const decisions: DecisionMap = { 1: "confirmed", 2: "confirmed", 3: "confirmed", 4: "confirmed" };
    expect(nextUndecided(queue, 2, decisions)).toBe(2);
    expect(nextUndecided(queue, 99, decisions)).toBe(queue.length - 1);
  });

  it("returns -1-safe index on an empty queue", () => {
    expect(nextUndecided([], 0, {})).toBe(-1);
  });
});

describe("decide — Y / N", () => {
  it("records a verdict without mutating the previous map", () => {
    const before: DecisionMap = { 1: "confirmed" };
    const after = withDecision(before, 2, "rejected");
    expect(after).toEqual({ 1: "confirmed", 2: "rejected" });
    expect(before).toEqual({ 1: "confirmed" });
  });

  it("builds an undo entry pointing at the row's queue position", () => {
    expect(historyEntryFor(queue, 3)).toEqual({ ids: [3], index: 2 });
  });

  it("advances focus past the row just decided", () => {
    const decisions = withDecision({}, 1, "confirmed");
    const i = queue.findIndex((r) => r.id === 1);
    expect(nextUndecided(queue, i + 1, decisions)).toBe(1);
  });
});

describe("accept all — A", () => {
  it("applies one verdict to every remaining id", () => {
    const decisions: DecisionMap = { 1: "rejected" };
    const remaining = remainingUndecidedIds(queue, decisions);
    expect(remaining).toEqual([2, 3, 4]);
    const after = withBatchDecision(decisions, remaining, "confirmed");
    expect(after).toEqual({ 1: "rejected", 2: "confirmed", 3: "confirmed", 4: "confirmed" });
  });

  it("pushes the whole batch as a single undo entry", () => {
    const history = pushHistory([], { ids: [2, 3, 4], index: 1 });
    expect(history).toHaveLength(1);
    expect(lastHistoryEntry(history)).toEqual({ ids: [2, 3, 4], index: 1 });
  });
});

describe("undo — U", () => {
  it("restores a single decision and returns focus to its row", () => {
    let decisions = withDecision({}, 3, "confirmed");
    let history = pushHistory([], historyEntryFor(queue, 3));

    const last = lastHistoryEntry(history)!;
    decisions = withoutDecisions(decisions, last.ids);
    history = popHistory(history);

    expect(decisions).toEqual({});
    expect(history).toEqual([]);
    expect(last.index).toBe(2);
  });

  it("restores an entire accept-all batch in one step", () => {
    const remaining = [2, 3, 4];
    let decisions = withBatchDecision({ 1: "rejected" }, remaining, "confirmed");
    let history = pushHistory([], { ids: remaining, index: 1 });

    const last = lastHistoryEntry(history)!;
    decisions = withoutDecisions(decisions, last.ids);
    history = popHistory(history);

    // The pre-batch decision survives; only the batch is rolled back.
    expect(decisions).toEqual({ 1: "rejected" });
    expect(history).toEqual([]);
    expect(remainingUndecidedIds(queue, decisions)).toEqual([2, 3, 4]);
  });

  it("is a no-op when there is nothing to undo", () => {
    expect(lastHistoryEntry([])).toBeUndefined();
  });

  it("unwinds multiple steps in reverse order", () => {
    let history = pushHistory([], historyEntryFor(queue, 1));
    history = pushHistory(history, historyEntryFor(queue, 2));
    expect(lastHistoryEntry(history)!.ids).toEqual([2]);
    history = popHistory(history);
    expect(lastHistoryEntry(history)!.ids).toEqual([1]);
  });

  it("caps undo history length", () => {
    let h: HistoryEntry[] = [];
    for (let i = 0; i < HISTORY_CAP + 25; i++) {
      h = pushHistory(h, { ids: [i + 1], index: 0 });
    }
    expect(h).toHaveLength(HISTORY_CAP);
    expect(h[0].ids[0]).toBe(26);
    expect(h[h.length - 1].ids[0]).toBe(HISTORY_CAP + 25);
  });

  it("popHistoryMatching only pops when ids match the top entry", () => {
    const h = [
      { ids: [1], index: 0 },
      { ids: [2], index: 1 },
    ];
    expect(popHistoryMatching(h, [1])).toEqual(h);
    expect(popHistoryMatching(h, [2])).toEqual([{ ids: [1], index: 0 }]);
  });
});

describe("retainDecisionsFor — surviving a re-hydrate mid multi-scan", () => {
  it("keeps verdicts whose detection is still pending and drops the rest", () => {
    const decisions: DecisionMap = { 1: "confirmed", 2: "rejected", 9: "confirmed" };
    expect(retainDecisionsFor(decisions, new Set([1, 2]))).toEqual({
      1: "confirmed",
      2: "rejected",
    });
  });
});

describe("visibleQueueRows — list windowing", () => {
  const long = Array.from({ length: 500 }, (_, i) => row(i + 1));

  it("renders the whole queue when it is short", () => {
    const { rows, windowed } = visibleQueueRows(queue, 0, {}, false);
    expect(windowed).toBe(false);
    expect(rows).toHaveLength(4);
  });

  it("windows a long queue to a fixed 80 rows", () => {
    const { rows, windowed } = visibleQueueRows(long, 200, {}, false);
    expect(windowed).toBe(true);
    expect(rows).toHaveLength(80);
    // Anchored 20 rows ahead of focus.
    expect(rows[0].id).toBe(181);
  });

  it("keeps a full 80-row window near the top instead of shrinking", () => {
    const { rows } = visibleQueueRows(long, 0, {}, false);
    expect(rows).toHaveLength(80);
    expect(rows[0].id).toBe(1);
  });

  it("applies the undecided-only filter before windowing", () => {
    const decisions: DecisionMap = { 1: "confirmed", 2: "rejected" };
    const { rows } = visibleQueueRows(queue, 0, decisions, true);
    expect(rows.map((r) => r.id)).toEqual([3, 4]);
  });

  it("filters the full queue before windowing on long lists", () => {
    // Decide the first 200 rows; undecided-only must still surface later ids,
    // not an empty slice of the early window.
    const decisions: DecisionMap = {};
    for (let i = 1; i <= 200; i++) decisions[i] = "confirmed";
    const { rows, windowed } = visibleQueueRows(long, 0, decisions, true);
    expect(windowed).toBe(true);
    expect(rows[0].id).toBe(201);
    expect(rows).toHaveLength(80);
  });
});
