/** Translates agent requests into the same guarded map operations used by the visible controls. */
import { useCallback, useMemo, useRef } from "react";
import { SCAN_MODELS } from "../config";
import { circleBbox } from "../lib/geo";
import { decideBatch, eraseCircle, mergeDetections } from "../lib/detectionsApi";
import { runScan } from "../lib/scanApi";
import type { MapTool, PlannedCircle } from "../types";
import type { AgentActions } from "./types";
import type { SidebarMode } from "../hooks/useSidebarMode";

export type UseAgentActionsParams = {
  model?: string;
  setScanning: (v: boolean) => void;
  /**
   * The same synchronous busy flags `useScanTools` gates its own tools on.
   * Reading only the `scanning` prop let an agent scan start in the frame before
   * React re-rendered a manual scan's state — two scans, one model.
   */
  scanningRef: React.MutableRefObject<boolean>;
  paintingRef: React.MutableRefObject<boolean>;
  /** Sync merge/erase busy — same double-submit class as scanningRef. */
  mergingRef: React.MutableRefObject<boolean>;
  scanCenter: [number, number];
  scanRadius: number;
  setScanCenter: (c: [number, number]) => void;
  setScanRadius: (r: number) => void;
  setPlannedCircles: React.Dispatch<React.SetStateAction<PlannedCircle[]>>;
  setActiveScanCircle: (c: PlannedCircle | null) => void;
  selectTool: (tool: MapTool) => void;
  setGridReviewMode: (v: boolean) => void;
  selectGridCell: (cellId: string) => void;
  setShowScan: (v: boolean) => void;
  setShowConfirmed: (v: boolean) => void;
  setShowGridWithBuildings: (v: boolean) => void;
  setAiFlyTarget: (t: [number, number] | null) => void;
  bumpFlyVersion: () => void;
  focusDetectionId: (id: number) => boolean;
  setSidebarMode: (mode: SidebarMode) => void;
  eraseFootprints: (ids: number[]) => Promise<{ ok: boolean; error?: string }>;
  hydratePendingQueue: (
    resetFocus?: boolean,
    opts?: { preserveDecisions?: boolean }
  ) => Promise<void | boolean>;
  refreshDetectionLayers: () => Promise<void>;
  bumpScanVersion: () => void;
  showScanLayer: () => void;
  setScanMsg: (msg: string | null) => void;
};

export function useAgentActions(deps: UseAgentActionsParams): AgentActions {
  const {
    model = SCAN_MODELS[0].id,
    setScanning,
    scanningRef,
    paintingRef,
    mergingRef,
    scanRadius,
    setScanCenter,
    setScanRadius,
    setPlannedCircles,
    setActiveScanCircle,
    selectTool,
    setGridReviewMode,
    selectGridCell,
    setShowScan,
    setShowConfirmed,
    setShowGridWithBuildings,
    setAiFlyTarget,
    bumpFlyVersion,
    focusDetectionId,
    setSidebarMode,
    eraseFootprints,
    hydratePendingQueue,
    refreshDetectionLayers,
    bumpScanVersion,
    showScanLayer,
    setScanMsg,
  } = deps;

  const circleSeq = useRef(1);
  /** Controller for the scan this hook currently owns (agent-driven scans only). */
  const scanAbortRef = useRef<AbortController | null>(null);

  /**
   * Controller for a new agent scan: aborts the one it supersedes and follows the
   * caller's signal, so "Stop" in the chat panel actually stops the scan instead
   * of only closing the SSE stream.
   */
  const beginScanRun = useCallback((external?: AbortSignal) => {
    scanAbortRef.current?.abort();
    const controller = new AbortController();
    scanAbortRef.current = controller;
    if (external) {
      if (external.aborted) controller.abort();
      else external.addEventListener("abort", () => controller.abort(), { once: true });
    }
    return controller;
  }, []);

  /** True when a scan or paint already owns the single loaded model. */
  const isBusy = useCallback(
    () => scanningRef.current || paintingRef.current || mergingRef.current,
    [scanningRef, paintingRef, mergingRef],
  );

  const refreshMap = useCallback(async () => {
    await Promise.all([
      hydratePendingQueue(false, { preserveDecisions: true }),
      refreshDetectionLayers(),
    ]);
    bumpScanVersion();
  }, [hydratePendingQueue, refreshDetectionLayers, bumpScanVersion]);

  const scanAt = useCallback<AgentActions["scanAt"]>(
    async (center, radiusM, opts) => {
      if (isBusy()) {
        return { ok: false, error: "App is busy — wait for the current operation to finish." };
      }
      scanningRef.current = true;
      const run = beginScanRun(opts?.signal);
      setScanning(true);
      showScanLayer();
      try {
        const res = await runScan(
          circleBbox(center, radiusM),
          opts?.model ?? model,
          center,
          radiusM,
          opts?.autoConfirm ?? false,
          opts?.onStatus ?? setScanMsg,
          run.signal,
        );
        if (run.signal.aborted) return { ok: false, error: "cancelled" };
        if (res.ok) {
          await hydratePendingQueue(true);
          await refreshDetectionLayers();
          bumpScanVersion();
          setSidebarMode("review");
        } else {
          setScanMsg(res.error ?? "Scan failed");
        }
        return { ok: res.ok, pending: res.count, error: res.error };
      } finally {
        if (scanAbortRef.current === run) {
          scanAbortRef.current = null;
          scanningRef.current = false;
          setScanning(false);
        }
      }
    },
    [
      isBusy,
      beginScanRun,
      scanningRef,
      model,
      setScanning,
      showScanLayer,
      hydratePendingQueue,
      refreshDetectionLayers,
      bumpScanVersion,
      setSidebarMode,
      setScanMsg,
    ],
  );

  const scanBbox = useCallback<AgentActions["scanBbox"]>(
    async (bbox, center, radiusM, opts) => {
      if (isBusy()) {
        return { ok: false, error: "App is busy" };
      }
      scanningRef.current = true;
      const run = beginScanRun(opts?.signal);
      setScanning(true);
      showScanLayer();
      try {
        const res = await runScan(
          bbox,
          opts?.model ?? model,
          center ?? undefined,
          radiusM ?? undefined,
          false,
          opts?.onStatus ?? setScanMsg,
          run.signal,
        );
        if (run.signal.aborted) return { ok: false, error: "cancelled" };
        if (res.ok) {
          await hydratePendingQueue(true);
          await refreshDetectionLayers();
          bumpScanVersion();
          setSidebarMode("review");
        }
        return { ok: res.ok, pending: res.count, error: res.error };
      } finally {
        if (scanAbortRef.current === run) {
          scanAbortRef.current = null;
          scanningRef.current = false;
          setScanning(false);
        }
      }
    },
    [
      isBusy,
      beginScanRun,
      scanningRef,
      model,
      setScanning,
      showScanLayer,
      hydratePendingQueue,
      refreshDetectionLayers,
      bumpScanVersion,
      setSidebarMode,
      setScanMsg,
    ],
  );

  const scanMultipleSquares = useCallback<AgentActions["scanMultipleSquares"]>(
    async (squares, onProgress, opts) => {
      if (isBusy()) {
        return { ok: false, totalPending: 0, completed: 0, error: "App is busy" };
      }
      scanningRef.current = true;
      const run = beginScanRun(opts?.signal);
      setScanning(true);
      showScanLayer();
      let pendingTotal = 0;
      let completed = 0;
      try {
        for (let i = 0; i < squares.length; i++) {
          const sq = squares[i];
          onProgress?.(i + 1, squares.length, `Scanning square ${i + 1} of ${squares.length}`);
          setActiveScanCircle({ id: circleSeq.current++, center: sq.center, radius: sq.radiusM });
          const res = await runScan(
            circleBbox(sq.center, sq.radiusM),
            model,
            sq.center,
            sq.radiusM,
            false,
            (line) => onProgress?.(i + 1, squares.length, line),
            run.signal,
          );
          if (run.signal.aborted) {
            return { ok: false, totalPending: pendingTotal, completed, error: "cancelled" };
          }
          if (!res.ok) {
            return {
              ok: false,
              totalPending: pendingTotal,
              completed,
              error: res.error ?? `Failed at square ${i + 1}`,
            };
          }
          pendingTotal += res.count;
          completed += 1;
          await hydratePendingQueue(false, { preserveDecisions: true });
          await refreshDetectionLayers();
        }
        await hydratePendingQueue(true);
        bumpScanVersion();
        setSidebarMode("review");
        return { ok: true, totalPending: pendingTotal, completed };
      } finally {
        if (scanAbortRef.current === run) {
          scanAbortRef.current = null;
          scanningRef.current = false;
          setActiveScanCircle(null);
          setScanning(false);
        }
      }
    },
    [
      isBusy,
      beginScanRun,
      scanningRef,
      model,
      setScanning,
      showScanLayer,
      setActiveScanCircle,
      hydratePendingQueue,
      refreshDetectionLayers,
      bumpScanVersion,
      setSidebarMode,
    ],
  );

  const eraseAt = useCallback<AgentActions["eraseAt"]>(
    async (center, radiusM) => {
      if (isBusy()) {
        return { ok: false, error: "App is busy" };
      }
      setShowScan(true);
      setShowConfirmed(true);
      const res = await eraseCircle(center, radiusM);
      if (res.ok) {
        await hydratePendingQueue(false, { preserveDecisions: true });
        await refreshDetectionLayers();
        bumpScanVersion();
      }
      return {
        ok: res.ok,
        erased: res.ok ? res.erased : undefined,
        error: res.ok ? undefined : res.error,
      };
    },
    [isBusy, setShowScan, setShowConfirmed, hydratePendingQueue, refreshDetectionLayers, bumpScanVersion],
  );

  const eraseIds = useCallback<AgentActions["eraseIds"]>(
    async (ids) => {
      if (ids.length === 0) return { ok: true };
      return eraseFootprints(ids);
    },
    [eraseFootprints],
  );

  const confirmIds = useCallback<AgentActions["confirmIds"]>(
    async (ids) => {
      if (ids.length === 0) return { ok: true };
      const ok = await decideBatch(ids, "confirmed");
      if (ok) await refreshMap();
      return { ok, error: ok ? undefined : "Confirm failed" };
    },
    [refreshMap],
  );

  const mergeIdsAction = useCallback<AgentActions["mergeIds"]>(
    async (ids) => {
      if (ids.length < 2) return { ok: false, error: "Need at least two ids to merge" };
      const res = await mergeDetections(ids);
      if (res.ok) await refreshMap();
      return { ok: res.ok, error: res.ok ? undefined : res.error };
    },
    [refreshMap],
  );

  const setScanSquare = useCallback<AgentActions["setScanSquare"]>(
    (center, radiusM) => {
      selectTool("single");
      setScanCenter(center);
      if (radiusM != null) setScanRadius(radiusM);
      setActiveScanCircle({
        id: circleSeq.current++,
        center,
        radius: radiusM ?? scanRadius,
      });
    },
    [selectTool, setScanCenter, setScanRadius, setActiveScanCircle, scanRadius],
  );

  const addPlannedSquares = useCallback<AgentActions["addPlannedSquares"]>(
    (squares) => {
      selectTool("multi");
      setPlannedCircles((prev) => [
        ...prev,
        ...squares.map((sq) => ({
          id: circleSeq.current++,
          center: sq.center,
          radius: sq.radiusM,
        })),
      ]);
    },
    [selectTool, setPlannedCircles],
  );

  const flyTo = useCallback<AgentActions["flyTo"]>(
    (lat, lng) => {
      setAiFlyTarget([lat, lng]);
      bumpFlyVersion();
    },
    [setAiFlyTarget, bumpFlyVersion],
  );

  const flyToBbox = useCallback<AgentActions["flyToBbox"]>(
    (bbox) => {
      const lat = (bbox[1] + bbox[3]) / 2;
      const lng = (bbox[0] + bbox[2]) / 2;
      flyTo(lat, lng);
    },
    [flyTo],
  );

  const focusDetection = useCallback<AgentActions["focusDetection"]>(
    (id) => {
      setAiFlyTarget(null);
      focusDetectionId(id);
    },
    [focusDetectionId, setAiFlyTarget],
  );

  const selectGridCellAction = useCallback<AgentActions["selectGridCell"]>(
    (cellId) => {
      selectGridCell(cellId);
    },
    [selectGridCell],
  );

  const enableGridReview = useCallback<AgentActions["enableGridReview"]>(
    (enabled) => {
      void setGridReviewMode(enabled);
    },
    [setGridReviewMode],
  );

  const setMapTool = useCallback<AgentActions["setMapTool"]>(
    (tool) => {
      selectTool(tool);
    },
    [selectTool],
  );

  const toggleLayer = useCallback<AgentActions["toggleLayer"]>(
    (layer, visible) => {
      if (layer === "scan") setShowScan(visible);
      else if (layer === "confirmed") setShowConfirmed(visible);
      else if (layer === "grid") setShowGridWithBuildings(visible);
    },
    [setShowScan, setShowConfirmed, setShowGridWithBuildings],
  );

  const switchToReviewTab = useCallback(() => {
    setSidebarMode("review");
  }, [setSidebarMode]);

  const switchToScanTab = useCallback(() => {
    setSidebarMode("scan");
  }, [setSidebarMode]);

  return useMemo(
    () => ({
      scanAt,
      scanBbox,
      scanMultipleSquares,
      eraseAt,
      eraseIds,
      confirmIds,
      mergeIds: mergeIdsAction,
      setScanSquare,
      addPlannedSquares,
      flyTo,
      flyToBbox,
      focusDetection,
      selectGridCell: selectGridCellAction,
      enableGridReview,
      setMapTool,
      toggleLayer,
      refreshMap,
      switchToReviewTab,
      switchToScanTab,
    }),
    [
      scanAt,
      scanBbox,
      scanMultipleSquares,
      eraseAt,
      eraseIds,
      confirmIds,
      mergeIdsAction,
      setScanSquare,
      addPlannedSquares,
      flyTo,
      flyToBbox,
      focusDetection,
      selectGridCellAction,
      enableGridReview,
      setMapTool,
      toggleLayer,
      refreshMap,
      switchToReviewTab,
      switchToScanTab,
    ],
  );
}
