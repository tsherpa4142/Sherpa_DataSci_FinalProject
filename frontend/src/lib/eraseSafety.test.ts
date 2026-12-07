import { afterEach, describe, expect, it, vi } from "vitest";
import { eraseCircle, eraseDetections, undoErase } from "./detectionsApi";

afterEach(() => vi.unstubAllGlobals());

describe("erase recovery tokens", () => {
  it("keeps exact event IDs for selected-building undo", async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      ids: [7], erased: 1, event_ids: [123],
    }), { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    expect(await eraseDetections([7])).toEqual({ ok: true, ids: [7], event_ids: [123] });
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ ids: [7] });
  });

  it("keeps circle-erase tokens too", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      ids: [7, 8], erased: 2, event_ids: [123, 124],
    }), { status: 200 })));
    expect(await eraseCircle([21, -83.7], 100)).toEqual({
      ok: true, ids: [7, 8], erased: 2, event_ids: [123, 124],
    });
  });

  it("sends event IDs, not building IDs, for undo", async () => {
    const fetch = vi.fn().mockResolvedValue(new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    expect(await undoErase([123])).toEqual({ ok: true });
    expect(fetch.mock.calls[0][0]).toContain("/undo-erase");
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ ids: [123] });
  });

  it("shows a conflict instead of pretending a newer review was undone", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: "Building changed after this erase",
    }), { status: 409 })));
    expect(await undoErase([123])).toEqual({ ok: false, error: "Building changed after this erase" });
  });
});
