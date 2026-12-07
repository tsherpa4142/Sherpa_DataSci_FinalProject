import { afterEach, describe, expect, it, vi } from "vitest";
import { paintAt } from "./detectionsApi";

const preview = {
  type: "FeatureCollection",
  candidates: 1,
  features: [{ type: "Feature", properties: { status: "preview" }, geometry: { type: "Polygon", coordinates: [] } }],
};
const ticket = (id: string) => ({ job_id: id, kind: "paint", status: "running", queue_position: null });
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

afterEach(() => vi.unstubAllGlobals());

describe("Paint recovery after API restart", () => {
  it("resubmits a lost preview once with the same click and returns its polygon", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(ticket("lost")))
      .mockResolvedValueOnce(response({ detail: "unknown or expired job id" }, 404))
      .mockResolvedValueOnce(response(ticket("recovered")))
      .mockResolvedValueOnce(response({ ...ticket("recovered"), status: "done", result: preview }));
    vi.stubGlobal("fetch", fetchMock);
    const out = await paintAt([21.14, -83.743]);
    expect(out).toEqual({ ok: true, feature: preview.features[0], candidates: 1 });
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      "/api/jobs/paint", "/api/jobs/lost", "/api/jobs/paint", "/api/jobs/recovered",
    ]);
    expect(fetchMock.mock.calls[2][1].body).toBe(fetchMock.mock.calls[0][1].body);
  });

  it("does not retry a genuine no-building result", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(ticket("empty")))
      .mockResolvedValueOnce(response({ detail: "no building found near click — try a clearer roof" }, 404));
    vi.stubGlobal("fetch", fetchMock);
    const out = await paintAt([21.14, -83.743]);
    expect(out.ok).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("stops after one recovery attempt if tickets keep disappearing", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response(ticket("lost")))
      .mockResolvedValueOnce(response({ detail: "unknown or expired job id" }, 404))
      .mockResolvedValueOnce(response(ticket("lost-again")))
      .mockResolvedValueOnce(response({ detail: "unknown or expired job id" }, 404));
    vi.stubGlobal("fetch", fetchMock);
    const out = await paintAt([21.14, -83.743]);
    expect(out.ok).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });
});
