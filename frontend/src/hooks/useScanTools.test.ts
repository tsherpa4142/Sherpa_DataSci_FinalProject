/**
 * The scan/paint guards are the only thing standing between a double-click and
 * two jobs competing for the one loaded model, so they are tested at the tick
 * level: both calls happen before React re-renders, which is exactly the case
 * the `scanning` state flag missed.
 */
import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/scanApi", () => ({ runScan: vi.fn() }));
vi.mock("../lib/detectionsApi", () => ({
  paintAt: vi.fn(),
  saveManualDetection: vi.fn(),
}));
vi.mock("../lib/paintLaterApi", () => ({
  fetchPaintLater: vi.fn(async () => []),
  addPaintLater: vi.fn(),
  deletePaintLater: vi.fn(),
  finishPaintLater: vi.fn(),
  savePaintLater: vi.fn(),
}));

import { paintAt, saveManualDetection } from "../lib/detectionsApi";
import { runScan } from "../lib/scanApi";
import { fetchPaintLater, addPaintLater, finishPaintLater, savePaintLater } from "../lib/paintLaterApi";
import { useScanTools, type UseScanToolsDeps } from "./useScanTools";

function deps(): UseScanToolsDeps {
  return {
    getReviewOps: () => ({
      hydratePendingQueue: vi.fn(async () => {}),
      refreshDetectionLayers: vi.fn(async () => {}),
      appendScanFeatures: vi.fn(),
      appendConfirmedFeatures: vi.fn(),
    }),
    bumpLayerVersions: vi.fn(),
    showScanLayer: vi.fn(),
    showConfirmedLayer: vi.fn(),
    mergingRef: { current: false },
    mapCenter: [42.29, -83.743],
  };
}

describe("useScanTools", () => {
  beforeEach(() => {
    vi.mocked(runScan).mockReset();
    vi.mocked(paintAt).mockReset();
    vi.mocked(saveManualDetection).mockReset();
    vi.mocked(fetchPaintLater).mockReset().mockResolvedValue([]);
    vi.mocked(addPaintLater).mockReset();
    vi.mocked(finishPaintLater).mockReset();
    vi.mocked(savePaintLater).mockReset();
  });

  const pin = { id: 1, lat: 42.25, lng: -83.75, cell_id: "r1c1", status: "queued" as const, error: null, detection_id: null };
  const roof = { type: "Feature" as const, properties: { id: 12, model: "paint", status: "pending" }, geometry: { type: "Polygon" as const, coordinates: [[[-83.7, 42.15], [-83.7, 42.151], [-83.701, 42.151], [-83.7, 42.15]]] } };

  it("saves queued roofs atomically as pending and removes completed pins from memory", async () => {
    vi.mocked(fetchPaintLater).mockResolvedValue([pin]);
    vi.mocked(paintAt).mockResolvedValue({ ok: true, feature: roof, candidates: 1 });
    vi.mocked(savePaintLater).mockResolvedValue({ ok: true, feature: roof });
    const tools = { ...deps(), showPaintApprovalLayer: vi.fn() };
    const ops = tools.getReviewOps();
    tools.getReviewOps = () => ops;
    const { result } = renderHook(() => useScanTools(tools));
    await act(async () => {});
    await act(async () => { await result.current.runPaintLater(); });
    expect(savePaintLater).toHaveBeenCalledWith(1, roof.geometry);
    expect(saveManualDetection).not.toHaveBeenCalled();
    expect(finishPaintLater).not.toHaveBeenCalled();
    expect(result.current.paintLaterPoints).toEqual([]);
    expect(ops.appendScanFeatures).toHaveBeenCalledWith([roof], { reveal: false });
    expect(tools.showPaintApprovalLayer).toHaveBeenCalled();
  });

  it("keeps a pin retryable if its save response is lost", async () => {
    vi.mocked(fetchPaintLater).mockResolvedValue([pin]);
    vi.mocked(paintAt).mockResolvedValue({ ok: true, feature: roof, candidates: 1 });
    vi.mocked(savePaintLater).mockResolvedValue({ ok: false, error: "offline" });
    const { result } = renderHook(() => useScanTools(deps()));
    await act(async () => {});
    await act(async () => { await result.current.runPaintLater(); });
    expect(result.current.paintLaterPoints).toEqual([pin]);
    expect(result.current.paintMsg).toContain("retry safely");
    expect(finishPaintLater).not.toHaveBeenCalled();
  });

  it("shows a queue load error instead of pretending no pins exist", async () => {
    vi.mocked(fetchPaintLater).mockRejectedValue(new Error("table missing"));
    const { result } = renderHook(() => useScanTools(deps()));
    await act(async () => {});
    expect(result.current.paintMsg).toContain("Could not load saved pins");
  });

  it("does not let a stale initial list erase a newly saved pin", async () => {
    let loaded: ((points: typeof pin[]) => void) | undefined;
    vi.mocked(fetchPaintLater).mockImplementation(() => new Promise((resolve) => { loaded = resolve; }));
    vi.mocked(addPaintLater).mockResolvedValue({ ok: true, point: pin });
    const { result } = renderHook(() => useScanTools(deps()));
    act(() => result.current.selectTool("paintlater"));
    await act(async () => { result.current.onScanCenter(pin.lat, pin.lng); });
    const older = { ...pin, id: 0 };
    await act(async () => { loaded?.([older]); });
    expect(result.current.paintLaterPoints).toEqual([older, pin]);
  });

  it("does not start queued paint while merging", async () => {
    vi.mocked(fetchPaintLater).mockResolvedValue([pin]);
    const tools = deps();
    tools.mergingRef.current = true;
    const { result } = renderHook(() => useScanTools(tools));
    await act(async () => {});
    await act(async () => { await result.current.runPaintLater(); });
    expect(paintAt).not.toHaveBeenCalled();
  });

  it("stops the queue after an in-flight save completes in the previous area", async () => {
    vi.mocked(fetchPaintLater).mockResolvedValue([pin, { ...pin, id: 2 }]);
    vi.mocked(paintAt).mockResolvedValue({ ok: true, feature: roof, candidates: 1 });
    let saved: ((value: Awaited<ReturnType<typeof savePaintLater>>) => void) | undefined;
    vi.mocked(savePaintLater).mockImplementation(() => new Promise((resolve) => { saved = resolve; }));
    const { result, unmount } = renderHook(() => useScanTools(deps()));
    await act(async () => {});
    await act(async () => { void result.current.runPaintLater(); });
    unmount();
    await act(async () => { saved?.({ ok: true, feature: roof }); });
    expect(paintAt).toHaveBeenCalledOnce();
    expect(finishPaintLater).not.toHaveBeenCalled();
  });

  it.each(["paint", "multipoint"] as const)("does not save a delayed %s result after leaving the area", async (tool) => {
    let finish: ((value: Awaited<ReturnType<typeof paintAt>>) => void) | undefined;
    vi.mocked(paintAt).mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    const { result, unmount } = renderHook(() => useScanTools(deps()));
    act(() => result.current.selectTool(tool));
    await act(async () => {
      if (tool === "paint") void result.current.runPaintAt(42.29, -83.743);
      else {
        result.current.onScanCenter(42.29, -83.743);
      }
    });
    if (tool === "multipoint") await act(async () => { void result.current.runMultiPoints(); });
    const signal = vi.mocked(paintAt).mock.calls[0][2];
    unmount();
    expect(signal?.aborted).toBe(true);
    await act(async () => {
      finish?.({ ok: true, feature: { type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [-83.7, 42.15] } }, candidates: 1 });
    });
    expect(saveManualDetection).not.toHaveBeenCalled();
  });

  it("runs one scan when Scan square is clicked twice before a re-render", async () => {
    let finish: ((value: Awaited<ReturnType<typeof runScan>>) => void) | undefined;
    vi.mocked(runScan).mockImplementation(
      () => new Promise((resolve) => { finish = resolve; })
    );

    const { result } = renderHook(() => useScanTools(deps()));
    await act(async () => {
      void result.current.handleScan();
      void result.current.handleScan();
    });

    expect(runScan).toHaveBeenCalledTimes(1);
    // The scan carries an abort signal, so a superseded run stops polling.
    expect(vi.mocked(runScan).mock.calls[0][6]).toBeInstanceOf(AbortSignal);

    await act(async () => {
      finish?.({ ok: true, features: { type: "FeatureCollection", features: [] }, count: 0 });
    });
    expect(result.current.scanning).toBe(false);
  });

  it("runs one paint when the map is clicked twice before a re-render", async () => {
    let finish: ((value: Awaited<ReturnType<typeof paintAt>>) => void) | undefined;
    vi.mocked(paintAt).mockImplementation(
      () => new Promise((resolve) => { finish = resolve; })
    );

    const { result } = renderHook(() => useScanTools(deps()));
    await act(async () => {
      void result.current.runPaintAt(42.29, -83.743);
      void result.current.runPaintAt(42.30, -83.73);
    });

    expect(paintAt).toHaveBeenCalledTimes(1);
    expect(vi.mocked(paintAt).mock.calls[0][2]).toBeInstanceOf(AbortSignal);

    await act(async () => {
      finish?.({ ok: false, error: "no polygon returned" });
    });
    expect(result.current.painting).toBe(false);
    expect(result.current.paintMsg).toBe("no polygon returned");
  });

  it.each(["paint", "multipoint"] as const)("saves %s results directly to the confirmed layer", async (tool) => {
    const feature = {
      type: "Feature" as const,
      properties: { id: 101, area_m2: 100 },
      geometry: { type: "Polygon" as const, coordinates: [[[-83.7, 42.15], [-83.7, 42.151], [-83.701, 42.151], [-83.7, 42.15]]] },
    };
    vi.mocked(paintAt).mockResolvedValue({ ok: true, feature, candidates: 1 });
    vi.mocked(saveManualDetection).mockResolvedValue({ ok: true, feature: { ...feature, properties: { ...feature.properties, status: "confirmed" } } });
    const tools = deps();
    const ops = tools.getReviewOps();
    tools.getReviewOps = () => ops;
    const { result } = renderHook(() => useScanTools(tools));
    act(() => result.current.selectTool(tool));
    if (tool === "paint") {
      await act(async () => { await result.current.runPaintAt(42.29, -83.743); });
    } else {
      act(() => result.current.onScanCenter(42.29, -83.743));
      await act(async () => { await result.current.runMultiPoints(); });
    }
    expect(saveManualDetection).toHaveBeenCalledWith(feature.geometry, { model: "paint", status: "confirmed" });
    expect(saveManualDetection).toHaveBeenCalledOnce();
    expect(tools.showConfirmedLayer).toHaveBeenCalledOnce();
    expect(ops.refreshDetectionLayers).toHaveBeenCalledOnce();
    expect(ops.hydratePendingQueue).not.toHaveBeenCalled();
    expect(result.current.paintPreview).toBeNull();
    expect(result.current.paintMsg).toMatch(/confirmed/);
  });

  it("keeps Paint busy through its automatic save and prevents duplicate roof clicks", async () => {
    const feature = { type: "Feature" as const, properties: { id: 101 }, geometry: { type: "Point" as const, coordinates: [-83.7, 42.15] } };
    vi.mocked(paintAt).mockResolvedValue({ ok: true, feature, candidates: 1 });
    let finish: ((value: Awaited<ReturnType<typeof saveManualDetection>>) => void) | undefined;
    vi.mocked(saveManualDetection).mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    const { result } = renderHook(() => useScanTools(deps()));
    await act(async () => { void result.current.runPaintAt(21, -83.7); });
    expect(result.current.painting).toBe(true);
    await act(async () => { await result.current.runPaintAt(42.16, -83.7); });
    expect(paintAt).toHaveBeenCalledOnce();
    expect(saveManualDetection).toHaveBeenCalledOnce();
    await act(async () => { finish?.({ ok: true, feature }); });
    expect(result.current.painting).toBe(false);
    expect(result.current.paintPreview).toBeNull();
  });

  it("retains a failed automatic save for explicit retry without rerunning segmentation", async () => {
    const feature = { type: "Feature" as const, properties: { id: 101 }, geometry: { type: "Point" as const, coordinates: [-83.7, 42.15] } };
    vi.mocked(paintAt).mockResolvedValue({ ok: true, feature, candidates: 1 });
    vi.mocked(saveManualDetection)
      .mockResolvedValueOnce({ ok: false, error: "API unreachable" })
      .mockResolvedValueOnce({ ok: true, feature });
    const tools = deps();
    const { result } = renderHook(() => useScanTools(tools));
    await act(async () => { await result.current.runPaintAt(21, -83.7); });
    expect(result.current.paintPreview).toEqual(feature);
    expect(result.current.paintMsg).toContain("Could not save building");
    expect(saveManualDetection).toHaveBeenCalledOnce();
    expect(tools.showConfirmedLayer).not.toHaveBeenCalled();
    await act(async () => { await result.current.savePaintPreview(); });
    expect(paintAt).toHaveBeenCalledOnce();
    expect(saveManualDetection).toHaveBeenCalledTimes(2);
    expect(result.current.paintPreview).toBeNull();
    expect(result.current.paintMsg).toContain("Saved confirmed building");
  });

  it("returns to building clicks without placing points after Points mode", () => {
    const { result } = renderHook(() => useScanTools(deps()));

    act(() => result.current.selectTool("multipoint"));
    act(() => result.current.onScanCenter(42.30, -83.73));
    expect(result.current.multiPoints).toHaveLength(1);

    act(() => result.current.selectTool("click"));
    expect(result.current.multiPoints).toHaveLength(0);
    expect(result.current.mapTool).toBe("click");

    act(() => result.current.onScanCenter(42.31, -83.74));
    expect(result.current.multiPoints).toHaveLength(0);
    expect(result.current.scanCenter).toEqual([42.29, -83.743]);
  });

  it("adds each multi-scan square to confirmed buildings without entering the pending queue", async () => {
    const hydratePendingQueue = vi.fn(async () => {});
    const refreshDetectionLayers = vi.fn(async () => {});
    const appendScanFeatures = vi.fn();
    const appendConfirmedFeatures = vi.fn();
    const tools = deps();
    tools.getReviewOps = () => ({
      hydratePendingQueue,
      refreshDetectionLayers,
      appendScanFeatures,
      appendConfirmedFeatures,
    });
    vi.mocked(runScan).mockResolvedValue({
      ok: true,
      features: {
        type: "FeatureCollection",
        features: [{
          type: "Feature",
          properties: { id: 7 },
          geometry: { type: "Point", coordinates: [-83.7, 42.25] },
        }],
      },
      count: 1,
      scanId: 4,
    });

    const { result } = renderHook(() => useScanTools(tools));
    act(() => result.current.selectTool("multi"));
    act(() => {
      result.current.setPlannedCircles([
        { id: 1, center: [42.25, -83.7], radius: 200 },
        { id: 2, center: [42.35, -83.8], radius: 200 },
      ]);
    });
    await act(async () => {
      await result.current.handleScan();
    });

    expect(runScan).toHaveBeenCalledTimes(2);
    expect(appendConfirmedFeatures).toHaveBeenCalledTimes(2);
    expect(appendScanFeatures).not.toHaveBeenCalled();
    expect(vi.mocked(runScan).mock.calls.every((call) => call[4] === true)).toBe(true);
    expect(hydratePendingQueue).not.toHaveBeenCalled();
    expect(refreshDetectionLayers).toHaveBeenCalledTimes(1);
  });
});
