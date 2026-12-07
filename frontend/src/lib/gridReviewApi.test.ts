import type { FeatureCollection } from "geojson";
import { afterEach, describe, expect, it, vi } from "vitest";
import { gridReviewState, applyGridStatuses, completeGridSection, reopenGridSection } from "./gridReviewApi";

function sections(...cells: [string, "pending" | "complete"][]): FeatureCollection {
  return {
    type: "FeatureCollection",
    features: cells.map(([id, status]) => ({
      type: "Feature",
      geometry: { type: "Point", coordinates: [0, 0] },
      properties: { id, status, completed_at: status === "complete" ? "t0" : null, reviewer: null },
    })),
  };
}

describe("applyGridStatuses", () => {
  it("shows a colleague's finished cell and drops one they reopened", () => {
    const before = sections(["r1c1", "pending"], ["r1c2", "complete"], ["r1c3", "pending"]);
    const { sections: after, changed, complete } = applyGridStatuses(before, {
      r1c1: { status: "complete", completed_at: "t1", reviewer: "colleague" },
    });
    expect(changed).toBe(true);
    expect(complete).toBe(1);
    const props = after.features.map((f) => f.properties);
    expect(props[0]).toMatchObject({ status: "complete", completed_at: "t1", reviewer: "colleague" });
    expect(props[1]).toMatchObject({ status: "pending", completed_at: null, reviewer: null });
    // Untouched cells keep their object identity.
    expect(after.features[2]).toBe(before.features[2]);
  });

  it("copies a community mark and clears it when the server drops the flag", () => {
    const before = sections(["r1c1", "pending"], ["r1c2", "complete"]);
    before.features[0].properties = { ...before.features[0].properties, community_status: "flagged" };
    const reviewed = applyGridStatuses(before, {
      r1c1: { status: "pending", completed_at: null, reviewer: null, community_status: "reviewed" },
    });
    expect(reviewed.changed).toBe(true);
    expect(reviewed.communityReviewed).toBe(1);
    expect(reviewed.communityFlagged).toBe(0);
    expect(reviewed.sections.features[0].properties).toMatchObject({ community_status: "reviewed" });
    expect(reviewed.sections.features[1].properties).toMatchObject({ status: "pending", community_status: null });

    const cleared = applyGridStatuses(reviewed.sections, {});
    expect(cleared.changed).toBe(true);
    expect(cleared.communityReviewed).toBe(0);
    expect(cleared.sections.features[0].properties).toMatchObject({ community_status: null });
  });

  it("returns the same collection when nothing moved", () => {
    const before = sections(["r1c1", "complete"], ["r1c2", "pending"]);
    const res = applyGridStatuses(before, {
      r1c1: { status: "complete", completed_at: "t0", reviewer: null },
    });
    expect(res.changed).toBe(false);
    expect(res.sections).toBe(before);
    expect(res.complete).toBe(1);
  });
});

it("syncs automated attribution and human approval even when completion stays the same", () => {
  const before = sections(["r1c1", "complete"]);
  const ai = applyGridStatuses(before, { r1c1: { status: "complete", completed_at: "t1", reviewer: "codex" } });
  expect(ai.aiReviewed).toBe(1);
  expect(gridReviewState(ai.sections.features[0].properties!)).toBe("ai_reviewed");
  const approved = applyGridStatuses(ai.sections, { r1c1: { status: "complete", completed_at: "t2", reviewer: "Sherpa" } });
  expect(approved.changed).toBe(true);
  expect(approved.complete).toBe(1);
  expect(approved.aiReviewed).toBe(0);
  expect(gridReviewState(approved.sections.features[0].properties!)).toBe("complete");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("grid review mutations", () => {
  it("returns the reason a section could not be marked complete", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ detail: "unknown cell id" }), {
          status: 404,
          headers: { "Content-Type": "application/json" },
        })
      )
    );

    const res = await completeGridSection("r12c34");

    expect(res).toEqual({ ok: false, error: "unknown cell id" });
  });

  it("reports network failures instead of looking like a no-op", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      })
    );

    const res = await reopenGridSection("r12c34");

    expect(res.ok).toBe(false);
    expect(res.ok === false && res.error).toContain("Could not reach the review API");
  });

  it("hands back the payload on success", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            cell_id: "r12c34",
            status: "complete",
            completed_at: "2025-01-01T00:00:00Z",
            done: false,
            next_id: "r12c35",
            next_center: { lng: -83.7, lat: 42.25 },
            next_bbox: { west: -83.8, south: 42.15, east: -83.7, north: 42.35 },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      )
    );

    const res = await completeGridSection("r12c34");

    expect(res.ok).toBe(true);
    expect(res.ok && res.result.next_id).toBe("r12c35");
  });
});
