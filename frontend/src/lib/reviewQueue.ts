/** Select and order pending footprints for keyboard review. */

import type { Feature } from "geojson";
import type {
  Decision,
  DecisionMap,
  HistoryEntry,
  QueueRow,
  QueueSort,
} from "../types";

/**
 * Turn a GeoJSON feature from the API into a flat review-queue row for the sidebar.
 *
 * @param f - A building detection feature with `properties` (id, lat, lng, scores).
 * @returns A `QueueRow` safe for list rendering and keyboard review.
 */
export function rowFromFeature(f: Feature): QueueRow {
  const p = (f.properties ?? {}) as Record<string, unknown>;
  return {
    id: Number(p.id),
    ...(p.revision ? {revision:String(p.revision)} : {}),
    lat: Number(p.lat),
    lng: Number(p.lng),
    confidence: p.confidence == null ? null : Number(p.confidence),
    area_m2: p.area_m2 == null ? null : Number(p.area_m2),
    model: String(p.model ?? ""),
  };
}

/**
 * Sort pending queue rows for triage (low confidence / large area first).
 *
 * Ties break on ascending id so the order is stable across re-sorts — reviewers
 * rely on the list not reshuffling under them.
 *
 * @param rows - Rows to order (not mutated).
 * @param mode - `"confidence"` lowest-first, `"area"` largest-first, `"id"` ascending.
 */
export function sortQueueRows(rows: QueueRow[], mode: QueueSort): QueueRow[] {
  const next = [...rows];
  if (mode === "confidence") {
    next.sort((a, b) => (a.confidence ?? 1) - (b.confidence ?? 1) || a.id - b.id);
  } else if (mode === "area") {
    next.sort((a, b) => (b.area_m2 ?? 0) - (a.area_m2 ?? 0) || a.id - b.id);
  } else {
    next.sort((a, b) => a.id - b.id);
  }
  return next;
}

/**
 * Find the next queue index at or after `from` that has no decision yet,
 * wrapping around to the start of the queue if nothing undecided remains ahead
 * (e.g. an earlier row was skipped and everything after it is done).
 *
 * @returns Index of the next undecided row, or the last row if none remain at all.
 */
export function nextUndecided(
  queue: QueueRow[],
  from: number,
  decisions: DecisionMap
): number {
  for (let i = from; i < queue.length; i++) if (!decisions[queue[i].id]) return i;
  // Bound the wrap-around by the queue, not by `from`: callers always pass
  // `from <= queue.length`, but an out-of-range `from` would otherwise read past
  // the end. Behavior for in-contract input is unchanged.
  const wrapEnd = Math.min(from, queue.length);
  for (let i = 0; i < wrapEnd; i++) if (!decisions[queue[i].id]) return i;
  return Math.min(from, queue.length - 1);
}

/** Record one accept/reject verdict. Returns a new map; `decisions` is untouched. */
export function withDecision(
  decisions: DecisionMap,
  id: number,
  decision: Decision
): DecisionMap {
  return { ...decisions, [id]: decision };
}

/** Apply the same verdict to many ids at once (accept-all / reject-all / erase). */
export function withBatchDecision(
  decisions: DecisionMap,
  ids: number[],
  decision: Decision
): DecisionMap {
  const next = { ...decisions };
  for (const id of ids) next[id] = decision;
  return next;
}

/** Drop verdicts for `ids`, returning them to undecided (undo, merge cleanup). */
export function withoutDecisions(decisions: DecisionMap, ids: number[]): DecisionMap {
  const next = { ...decisions };
  for (const id of ids) delete next[id];
  return next;
}

/** Keep only verdicts whose detection is still pending in the database. */
export function retainDecisionsFor(
  decisions: DecisionMap,
  keepIds: Set<number>
): DecisionMap {
  const next: DecisionMap = {};
  for (const [k, v] of Object.entries(decisions)) {
    const id = Number(k);
    if (keepIds.has(id)) next[id] = v;
  }
  return next;
}

/** Detection ids still awaiting a human decision, in queue order. */
export function remainingUndecidedIds(
  queue: QueueRow[],
  decisions: DecisionMap
): number[] {
  return queue.filter((r) => !decisions[r.id]).map((r) => r.id);
}

/**
 * Build the undo entry for a single decision.
 *
 * `index` is where the row sits in the queue, so undo returns focus to the item
 * the reviewer just acted on rather than wherever they have since scrolled.
 */
export function historyEntryFor(queue: QueueRow[], id: number): HistoryEntry {
  return { ids: [id], index: queue.findIndex((r) => r.id === id) };
}

/** Push one undo step onto the stack (capped so long sessions stay bounded). */
export const HISTORY_CAP = 100;

export function pushHistory(history: HistoryEntry[], entry: HistoryEntry): HistoryEntry[] {
  const next = [...history, entry];
  return next.length > HISTORY_CAP ? next.slice(next.length - HISTORY_CAP) : next;
}

/** Most recent undo step, or `undefined` when there is nothing to undo. */
export function lastHistoryEntry(history: HistoryEntry[]): HistoryEntry | undefined {
  return history[history.length - 1];
}

/** Pop the most recent undo step. */
export function popHistory(history: HistoryEntry[]): HistoryEntry[] {
  return history.slice(0, -1);
}

/** Pop the most recent undo step only when it matches ``ids`` (safe under races). */
export function popHistoryMatching(
  history: HistoryEntry[],
  ids: number[]
): HistoryEntry[] {
  const last = history[history.length - 1];
  if (
    !last ||
    last.ids.length !== ids.length ||
    last.ids.some((id, i) => id !== ids[i])
  ) {
    return history;
  }
  return history.slice(0, -1);
}

/**
 * Rows to actually render in the sidebar list.
 *
 * Long queues (thousands of rows after a wide scan) are windowed around the
 * focused row so the DOM stays small; short queues render whole.
 *
 * Undecided-only is applied *before* windowing so the filter covers the full
 * queue, not just the current window slice.
 *
 * @returns The rows to render plus whether windowing actually kicked in.
 */
export function visibleQueueRows(
  queue: QueueRow[],
  qIndex: number,
  decisions: DecisionMap,
  undecidedOnly: boolean,
  opts: { windowThreshold?: number; before?: number; windowSize?: number } = {}
): { rows: QueueRow[]; windowed: boolean } {
  const { windowThreshold = 120, before = 20, windowSize = 80 } = opts;
  const filtered = undecidedOnly ? queue.filter((r) => !decisions[r.id]) : queue;
  // Focus index is on the full queue; map it into the filtered list when possible.
  const focusId = queue[qIndex]?.id;
  const focusInFiltered =
    focusId == null ? 0 : Math.max(0, filtered.findIndex((r) => r.id === focusId));
  const windowed = filtered.length > windowThreshold;
  const start = windowed ? Math.max(0, focusInFiltered - before) : 0;
  const rows = windowed
    ? filtered.slice(start, Math.min(filtered.length, start + windowSize))
    : filtered;
  return { rows, windowed };
}
