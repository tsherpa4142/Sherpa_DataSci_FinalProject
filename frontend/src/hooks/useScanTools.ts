/** Coordinate point and square scans, roof painting and the resulting layer updates. */

import { useCallback, useEffect, useRef, useState } from "react";
import type { Feature } from "geojson";
import { SCAN_MODELS, SCAN_RADIUS_DEFAULT } from "../config";
import { circleBbox } from "../lib/geo";
import { paintAt, saveManualDetection } from "../lib/detectionsApi";
import {
  addPaintLater,
  deletePaintLater,
  fetchPaintLater,
  finishPaintLater,
  savePaintLater,
  type PaintLaterPoint,
} from "../lib/paintLaterApi";
import { runScan, type ScanResult } from "../lib/scanApi";
import type { MapTool, PlannedCircle, PlannedPoint, SelProps } from "../types";

/**
 * Pull the database ids out of a finished scan's results.
 *
 * Needed so an Undo can name exactly the buildings that scan created. Anything
 * without a real id is dropped rather than guessed at — undoing the wrong rows
 * would delete work somebody else confirmed.
 */
function detectionIdsFromScan(res: ScanResult): number[] {
  if (!res.features) return [];
  return res.features.features
    .map((f) => Number((f.properties as { id?: unknown } | null)?.id))
    .filter((id): id is number => Number.isFinite(id) && id > 0);
}

/** Review-side operations the scan flows call once a scan lands. */
export interface ReviewOps {
  hydratePendingQueue: (
    resetFocus?: boolean,
    opts?: { preserveDecisions?: boolean }
  ) => Promise<void | boolean>;
  refreshDetectionLayers: () => Promise<void>;
  /** Add this square's footprints locally instead of re-downloading every pending row. */
  appendScanFeatures: (feats: Feature[], opts?: { reveal?: boolean }) => void;
  /** Add newly confirmed scan results to the map without entering the review queue. */
  appendConfirmedFeatures: (feats: Feature[]) => void;
}

/** One reversible map action for the unified Scan/Erase Undo stack. */
export type MapAction =
  | { kind: "erase"; ids: number[]; eventIds: number[] }
  | { kind: "scan"; scanId: number; detectionIds: number[] };

export interface UseScanToolsDeps {
  /**
   * Read the review operations lazily. App points this at a ref it populates
   * after `useReviewQueue` runs — see the circular-dependency note above.
   */
  getReviewOps: () => ReviewOps;
  /** Repaint the unconfirmed + confirmed GeoJSON layers (handlers went stale). */
  bumpLayerVersions: () => void;
  /** Reveal the unconfirmed layer when a tool produces new pending rows. */
  showScanLayer: () => void;
  /** Reveal newly saved confirmed footprints even if the layer was hidden. */
  showConfirmedLayer: () => void;
  /** Reveal footprints painted from the deferred queue, still waiting for approval. */
  showPaintApprovalLayer?: () => void;
  /** Sync busy flag for merge/erase — same reason as scanningRef / paintingRef. */
  mergingRef: React.MutableRefObject<boolean>;
  /** Current area's map center — where the scan-square tool starts before the
   * user has clicked anywhere (was a fixed Ann Arbor default; now area-driven). */
  mapCenter: [number, number];
  /** Push a successful scan onto App's LIFO Undo stack (one entry per square). */
  onMapAction?: (action: MapAction) => void;
}

export function useScanTools(deps: UseScanToolsDeps) {
  /** Fixed CV model id passed to `/api/scan` (only SAM 3 is available). */
  const [model, setModel] = useState<string>(SCAN_MODELS[0].id);

  const [scanning, setScanning] = useState(false);
  const [scanMsg, setScanMsg] = useState<string | null>(null);
  const [placedScanCenter, setScanCenter] = useState<[number, number] | null>(null);
  const scanCenter = placedScanCenter ?? deps.mapCenter;
  const [scanRadius, setScanRadius] = useState(SCAN_RADIUS_DEFAULT);
  const [mapTool, setMapTool] = useState<MapTool>("single");
  const [plannedCircles, setPlannedCircles] = useState<PlannedCircle[]>([]);
  const [activeScanCircle, setActiveScanCircle] = useState<PlannedCircle | null>(null);
  const [pickPoint, setPickPoint] = useState<[number, number] | null>(null);
  const [copiedMsg, setCopiedMsg] = useState<string | null>(null);
  const [eraseOnClick, setEraseOnClick] = useState(false);
  const [multiPoints, setMultiPoints] = useState<PlannedPoint[]>([]);
  const [paintPreview, setPaintPreview] = useState<Feature | null>(null);
  const [paintClick, setPaintClick] = useState<[number, number] | null>(null);
  const [painting, setPainting] = useState(false);
  const [paintMsg, setPaintMsg] = useState<string | null>(null);
  const [paintLaterPoints, setPaintLaterPoints] = useState<PaintLaterPoint[]>([]);
  const changedPins = useRef(new Set<number>());
  const pinLoadPending = useRef(true);
  /** Monotonic ids so list keys stay stable when items are removed. */
  const circleSeq = useRef(1);
  const pointSeq = useRef(1);

  /**
   * Synchronous mirrors of `scanning` / `painting`.
   *
   * The state flags only flip on the next render, so two clicks inside one frame
   * (or a click plus an agent tool call) both read `false` and start a second
   * scan against the same model. These refs are set before the first await, so
   * the second caller sees the busy flag the first one set. App hands them to
   * `useAgentActions` for the same reason.
   */
  const scanningRef = useRef(false);
  const paintingRef = useRef(false);
  /**
   * Abort the previous scan/paint when a new one starts: the superseded run keeps
   * polling its job otherwise and its result lands on top of the newer one.
   */
  const scanAbortRef = useRef<AbortController | null>(null);
  const paintAbortRef = useRef<AbortController | null>(null);

  // AreaApp unmounts this workspace when the study area changes. Stop delayed
  // results before they can save a roof using the new area's request header.
  useEffect(() => () => {
    scanAbortRef.current?.abort();
    paintAbortRef.current?.abort();
  }, []);

  useEffect(() => {
    let cancelled = false;
    void fetchPaintLater().then((points) => {
      if (cancelled) return;
      const changed = new Set(changedPins.current);
      pinLoadPending.current = false;
      changedPins.current.clear();
      setPaintLaterPoints((current) => {
        const merged = new Map(points.filter((point) => !changed.has(point.id)).map((point) => [point.id, point]));
        for (const point of current) if (changed.has(point.id)) merged.set(point.id, point);
        return Array.from(merged.values()).sort((a, b) => a.id - b.id);
      });
    }).catch((error: unknown) => {
      if (!cancelled) {
        pinLoadPending.current = false;
        changedPins.current.clear();
        setPaintMsg(`Could not load saved pins: ${String(error)}`);
      }
    });
    return () => {
      cancelled = true;
    };
  }, []);

  /** Fresh controller for a scan/paint, aborting whatever it replaces. */
  function beginRun(ref: React.MutableRefObject<AbortController | null>): AbortController {
    ref.current?.abort();
    const controller = new AbortController();
    ref.current = controller;
    return controller;
  }

  // Derived flags: which map-click behavior `onScanCenter` should use.
  const multiMode = mapTool === "multi";
  const pointMode = mapTool === "point";
  const multiPointMode = mapTool === "multipoint";
  const paintMode = mapTool === "paint";
  const paintLaterMode = mapTool === "paintlater";
  const circleSelectMode = mapTool === "circle";
  /** Select mode deliberately makes blank-map clicks no-ops; grid-cell clicks
   * are handled by the Grid Review layer in FootprintMap. */
  const selectMode = mapTool === "select";

  const depsRef = useRef(deps);
  depsRef.current = deps;

  /** Reset paint-tool UI after switching modes or discarding a preview. */
  const clearPaintState = useCallback(() => {
    setPaintPreview(null);
    setPaintClick(null);
    setPaintMsg(null);
  }, []);

  /** Reset placement UI when leaving GPS or Multiple-point modes. */
  const clearPointState = useCallback(() => {
    setPickPoint(null);
    setCopiedMsg(null);
    setMultiPoints([]);
    setEraseOnClick(false);
  }, []);

  /** Switch map tool and clear placement state from other modes. */
  const selectTool = useCallback(
    (tool: MapTool) => {
      setMapTool(tool);
      if (tool === "single") setScanCenter((center) => center ?? depsRef.current.mapCenter);
      if (tool !== "multi") setPlannedCircles([]);
      if (tool !== "single" && tool !== "multi") setActiveScanCircle(null);
      if (tool === "point") {
        setMultiPoints([]);
        clearPaintState();
      } else if (tool === "multipoint") {
        setPickPoint(null);
        setCopiedMsg(null);
        clearPaintState();
      } else if (tool === "paint") {
        clearPointState();
      } else {
        clearPointState();
        clearPaintState();
      }
    },
    [clearPaintState, clearPointState]
  );

  /** Save a segmented roof; retain its geometry for a manual retry on failure. */
  const persistPaintFeature = useCallback(async (feature: Feature) => {
    if (!feature.geometry) {
      setPaintMsg("No building geometry returned. Try another roof.");
      return;
    }
    setPaintPreview(feature);
    setPaintMsg("Saving to Confirmed buildings…");
    const res = await saveManualDetection(feature.geometry, {
      model: "paint",
      status: "confirmed",
    });
    if (!res.ok) {
      setPaintMsg(`Could not save building: ${res.error}`);
      return;
    }
    setPaintPreview(null);
    setPaintClick(null);
    setPaintMsg(`Saved confirmed building #${Number((res.feature.properties as SelProps)?.id)}`);
    depsRef.current.showConfirmedLayer();
    const ops = depsRef.current.getReviewOps();
    ops.appendConfirmedFeatures([res.feature]);
    await ops.refreshDetectionLayers();
  }, []);

  /** Segment one roof click and save directly to Confirmed buildings. */
  const runPaintAt = useCallback(async (lat: number, lng: number) => {
    if (paintingRef.current || scanningRef.current || depsRef.current.mergingRef.current) return;
    paintingRef.current = true;
    const run = beginRun(paintAbortRef);
    setPainting(true);
    setPaintClick([lat, lng]);
    setPaintMsg("Painting building…");
    setPaintPreview(null);
    try {
      const res = await paintAt([lat, lng], undefined, run.signal);
      // Superseded by a newer paint — that run owns the preview and the flags.
      if (run.signal.aborted) return;
      if (!res.ok) {
        setPaintMsg(res.error);
        return;
      }
      await persistPaintFeature(res.feature);
    } finally {
      if (paintAbortRef.current === run) {
        paintAbortRef.current = null;
        paintingRef.current = false;
        setPainting(false);
      }
    }
  }, [persistPaintFeature]);

  /**
   * Handle a map click at (lat, lng). Behavior depends on the active tool:
   * point → set pick point; multipoint → add to list; paint → run segmenter;
   * multi → add planned square; select/click/circle → do nothing here;
   * single → move scan center.
   * Ignored while a scan or paint request is in flight.
   */
  const onScanCenter = useCallback(
    (lat: number, lng: number) => {
      if (scanningRef.current || paintingRef.current) return;
      if (selectMode || mapTool === "click" || circleSelectMode) return;
      if (pointMode) {
        setPickPoint([lat, lng]);
        setCopiedMsg(null);
        return;
      }
      if (multiPointMode) {
        const id = pointSeq.current++;
        setMultiPoints((prev) => [...prev, { id, center: [lat, lng] }]);
        return;
      }
      if (paintMode) {
        void runPaintAt(lat, lng);
        return;
      }
      if (paintLaterMode) {
        void dropPaintLaterPin(lat, lng);
        return;
      }
      if (multiMode) {
        const id = circleSeq.current++;
        setPlannedCircles((prev) => [...prev, { id, center: [lat, lng], radius: scanRadius }]);
        return;
      }
      setScanCenter([lat, lng]);
    },
    [
      multiMode,
      pointMode,
      multiPointMode,
      paintMode,
      paintLaterMode,
      selectMode,
      mapTool,
      circleSelectMode,
      scanRadius,
      runPaintAt,
    ]
  );

  /**
   * Store a roof pinpoint without starting segmentation or changing a cell.
   * The pin is in paint_later_point, so a refresh still has it.
   */
  const dropPaintLaterPin = useCallback(async (lat: number, lng: number) => {
    const saved = await addPaintLater(lat, lng);
    if (!saved.ok) {
      setPaintMsg(saved.error);
      return;
    }
    if (pinLoadPending.current) changedPins.current.add(saved.point.id);
    setPaintLaterPoints((prev) => [...prev, saved.point]);
    setPaintMsg("Pinned for later. Cell approval is unchanged.");
  }, []);

  const removePaintLaterPin = useCallback(async (id: number) => {
    if (paintingRef.current) return;
    if (pinLoadPending.current) changedPins.current.add(id);
    const removed = await deletePaintLater(id);
    if (!removed.ok) {
      setPaintMsg(removed.error ?? "Could not remove pin");
      return;
    }
    setPaintLaterPoints((prev) => prev.filter((point) => point.id !== id));
  }, []);

  /**
   * Segment every queued or failed pinpoint and save each roof as pending.
   *
   * Pending, with model "paint", is what the "Manually added structures for
   * approval" layer draws. reveal:false keeps this from also turning on the
   * general unconfirmed layer. Grid green, yellow, and light blue are not
   * written here; accepting a footprint later uses the normal confirm action.
   */
  const runPaintLater = useCallback(async () => {
    const waiting = paintLaterPoints.filter((point) => point.status !== "done");
    if (paintingRef.current || scanningRef.current || depsRef.current.mergingRef.current || waiting.length === 0) return;
    if (pinLoadPending.current) for (const point of waiting) changedPins.current.add(point.id);
    paintingRef.current = true;
    const run = beginRun(paintAbortRef);
    setPainting(true);
    let saved = 0;
    let failed = 0;
    try {
      for (let i = 0; i < waiting.length; i++) {
        const point = waiting[i];
        setPaintMsg(`Painting ${i + 1} of ${waiting.length}…`);
        const painted = await paintAt([point.lat, point.lng], undefined, run.signal);
        if (run.signal.aborted) return;
        if (!painted.ok || !painted.feature.geometry) {
          failed += 1;
          const error = painted.ok ? "no geometry" : painted.error;
          const recorded = await finishPaintLater(point.id, { error });
          if (run.signal.aborted) return;
          if (!recorded.ok) {
            setPaintMsg(`Could not update pin #${point.id}: ${recorded.error}`);
            return;
          }
          setPaintLaterPoints((prev) => prev.map((item) => (
            item.id === point.id ? { ...item, status: "failed", error } : item
          )));
          continue;
        }
        const savedRes = await savePaintLater(point.id, painted.feature.geometry);
        if (run.signal.aborted) return;
        if (!savedRes.ok) {
          // The server may have committed before the response was lost. Leave
          // the pin retryable; its atomic save returns the same building next time.
          setPaintMsg(`Could not save pin #${point.id}: ${savedRes.error}. Run again to retry safely.`);
          return;
        }
        depsRef.current.getReviewOps().appendScanFeatures([savedRes.feature], { reveal: false });
        depsRef.current.showPaintApprovalLayer?.();
        saved += 1;
        setPaintLaterPoints((prev) => prev.filter((item) => item.id !== point.id));
      }
      setPaintMsg(
        `Paint later done — ${saved} waiting for approval` + (failed > 0 ? ` · ${failed} failed` : "")
      );
      depsRef.current.showPaintApprovalLayer?.();
    } finally {
      if (paintAbortRef.current === run) {
        paintAbortRef.current = null;
        paintingRef.current = false;
        setPainting(false);
      }
    }
  }, [paintLaterPoints]);

  /** Explicit retry when the automatic save failed. Never retry a write automatically. */
  const savePaintPreview = useCallback(async () => {
    if (!paintPreview?.geometry || paintingRef.current || depsRef.current.mergingRef.current) return;
    paintingRef.current = true;
    setPainting(true);
    try {
      await persistPaintFeature(paintPreview);
    } finally {
      paintingRef.current = false;
      setPainting(false);
    }
  }, [paintPreview, persistPaintFeature]);

  /**
   * Paint + save each placed multi-point directly as a confirmed building.
   * Processes sequentially; removes each point from the list after a good save.
   */
  const runMultiPoints = useCallback(async () => {
    if (paintingRef.current || scanningRef.current || multiPoints.length === 0) return;
    paintingRef.current = true;
    const run = beginRun(paintAbortRef);
    setPainting(true);
    depsRef.current.showScanLayer();
    let saved = 0;
    let failed = 0;
    const points = [...multiPoints];
    try {
      for (let i = 0; i < points.length; i++) {
        const pt = points[i];
        setPaintClick(pt.center);
        setPaintMsg(`Painting ${i + 1} of ${points.length}…`);
        const painted = await paintAt(pt.center, undefined, run.signal);
        if (run.signal.aborted) return;
        if (!painted.ok || !painted.feature.geometry) {
          failed += 1;
          setPaintMsg(
            `Point ${i + 1}/${points.length} failed: ${painted.ok ? "no geometry" : painted.error}`
          );
          continue;
        }
        setPaintPreview(painted.feature);
        const savedRes = await saveManualDetection(painted.feature.geometry, {
          model: "paint",
          status: "confirmed",
        });
        if (!savedRes.ok) {
          failed += 1;
          setPaintMsg(`Point ${i + 1}/${points.length} save failed: ${savedRes.error}`);
          continue;
        }
        saved += 1;
        depsRef.current.showConfirmedLayer();
        setMultiPoints((prev) => prev.filter((p) => p.id !== pt.id));
      }
      setPaintPreview(null);
      setPaintClick(null);
      setPaintMsg(
        `Done — ${saved} saved as confirmed` + (failed > 0 ? ` · ${failed} failed` : "")
      );
      const ops = depsRef.current.getReviewOps();
      await ops.refreshDetectionLayers();
    } finally {
      if (paintAbortRef.current === run) {
        paintAbortRef.current = null;
        paintingRef.current = false;
        setPainting(false);
      }
    }
  }, [multiPoints]);

  /** Copy the pick-point coordinates to the clipboard as "lat, lng". */
  /** Clear the dropped GPS pin and its copy feedback (GPS tool → Clear). */
  const clearPickPoint = useCallback(() => {
    setPickPoint(null);
    setCopiedMsg(null);
  }, []);

  /**
   * Copy the picked map location to the clipboard as "latitude, longitude".
   *
   * Six decimal places is roughly 10 cm — enough to paste into ArcGIS, a GPS, or
   * a message to someone doing a field visit.
   */
  const copyPickPoint = useCallback(async () => {
    if (!pickPoint) return;
    const text = `${pickPoint[0].toFixed(6)}, ${pickPoint[1].toFixed(6)}`;
    try {
      await navigator.clipboard.writeText(text);
      setCopiedMsg("Copied");
    } catch {
      setCopiedMsg("Copy failed — select the coords manually");
    }
  }, [pickPoint]);

  /**
   * Scan each planned square in order (A → B → C…), persisting confirmed
   * results after every square. On failure, restores the unprocessed squares so
   * the user can retry from the point of failure.
   */
  const handleMultiScan = useCallback(async () => {
    if (scanningRef.current || paintingRef.current) return;
    if (plannedCircles.length === 0) {
      setScanMsg("Click the map to place squares first");
      return;
    }
    // Snapshot so A→B→C order is fixed even if the user edits the list.
    const planned = [...plannedCircles];
    const total = planned.length;
    scanningRef.current = true;
    const run = beginRun(scanAbortRef);
    setScanning(true);
    let confirmedTotal = 0;
    let skippedTotal = 0;
    try {
      for (let i = 0; i < total; i++) {
        const c = planned[i];
        setActiveScanCircle(c);
        setPlannedCircles(planned.slice(i + 1)); // remaining still visible on map
        setScanMsg(`Scanning square ${i + 1} of ${total}… (saving confirmed, then next)`);
        const res = await runScan(
          circleBbox(c.center, c.radius),
          model,
          c.center,
          c.radius,
          true,
          (line) => setScanMsg(`Square ${i + 1} of ${total} — ${line}`),
          run.signal
        );
        if (run.signal.aborted) return;
        const ops = depsRef.current.getReviewOps();
        if (!res.ok) {
          // Put unfinished squares back so the user can retry from the failure.
          setPlannedCircles(planned.slice(i));
          setScanMsg(
            `Stopped at square ${i + 1}/${total}: ${res.error ?? "scan failed"}. ` +
              `${confirmedTotal} confirmed already saved — remaining squares kept.`
          );
          await ops.refreshDetectionLayers();
          return;
        }
        confirmedTotal += res.count;
        depsRef.current.showConfirmedLayer();
        skippedTotal += res.stored?.skipped ?? 0;
        if (res.scanId != null) {
          depsRef.current.onMapAction?.({
            kind: "scan",
            scanId: res.scanId,
            detectionIds: detectionIdsFromScan(res),
          });
        }
        // The scan response already contains this square. Merging it locally
        // keeps the confirmed map current between squares without queueing results.
        ops.appendConfirmedFeatures(res.features?.features ?? []);
        setScanMsg(
          `Square ${i + 1}/${total} saved — ${res.count} new` +
            (res.stored?.skipped ? ` · ${res.stored.skipped} already found/skipped` : "") +
            (i + 1 < total ? ` → next square…` : "")
        );
      }
      setScanMsg(
        `Done — ${confirmedTotal} new confirmed buildings saved` +
          (skippedTotal > 0 ? `  ·  ${skippedTotal} already found/skipped` : "") +
          `.`
      );
      const ops = depsRef.current.getReviewOps();
      await ops.refreshDetectionLayers();
    } finally {
      if (scanAbortRef.current === run) {
        scanAbortRef.current = null;
        scanningRef.current = false;
        setActiveScanCircle(null);
        setScanning(false);
      }
    }
  }, [plannedCircles, model]);

  /** Run a CV scan for the active tool: one square, or delegate to multi-scan. */
  const handleScan = useCallback(async () => {
    if (multiMode) {
      await handleMultiScan();
      return;
    }
    if (scanningRef.current || paintingRef.current) return;
    const bbox = circleBbox(scanCenter, scanRadius);
    scanningRef.current = true;
    const run = beginRun(scanAbortRef);
    setScanning(true);
    setScanMsg("Scanning area…");
    try {
      const res = await runScan(
        bbox,
        model,
        scanCenter,
        scanRadius,
        true,
        setScanMsg,
        run.signal
      );
      if (run.signal.aborted) return;
      if (res.ok && res.features) {
        const skipped = res.stored?.skipped ?? 0;
        const reasons = res.stored?.by_reason ?? {};
        const reasonBits = Object.entries(reasons)
          .filter(([, n]) => n > 0)
          .map(([k, n]) => `${k.replace(/_/g, " ")} ${n}`)
          .join(", ");
        setScanMsg(
          `${res.count} new confirmed` +
            (skipped > 0 ? `  ·  ${skipped} skipped` : "") +
            (reasonBits ? ` (${reasonBits})` : "")
        );
        if (res.scanId != null) {
          depsRef.current.onMapAction?.({
            kind: "scan",
            scanId: res.scanId,
            detectionIds: detectionIdsFromScan(res),
          });
        }
        depsRef.current.showConfirmedLayer();
        // Reload the confirmed map; existing pending review decisions stay intact.
        const ops = depsRef.current.getReviewOps();
        await ops.refreshDetectionLayers();
      } else {
        setScanMsg(res.error ?? "scan failed");
      }
    } finally {
      if (scanAbortRef.current === run) {
        scanAbortRef.current = null;
        scanningRef.current = false;
        setScanning(false);
      }
    }
  }, [multiMode, scanCenter, scanRadius, model, handleMultiScan]);

  return {
    model,
    setModel,
    scanning,
    setScanning,
    /** Synchronous busy flags — see the refs above; shared with the agent actions. */
    scanningRef,
    paintingRef,
    painting,
    scanMsg,
    setScanMsg,
    paintMsg,
    setPaintMsg,
    scanCenter,
    scanSquarePlaced: placedScanCenter !== null,
    setScanCenter,
    scanRadius,
    setScanRadius,
    mapTool,
    multiMode,
    pointMode,
    multiPointMode,
    paintMode,
    paintLaterMode,
    paintLaterPoints,
    removePaintLaterPin,
    circleSelectMode,
    selectMode,
    plannedCircles,
    setPlannedCircles,
    activeScanCircle,
    setActiveScanCircle,
    pickPoint,
    clearPickPoint,
    copiedMsg,
    eraseOnClick,
    setEraseOnClick,
    multiPoints,
    setMultiPoints,
    paintPreview,
    paintClick,
    selectTool,
    onScanCenter,
    runPaintAt,
    savePaintPreview,
    runMultiPoints,
    runPaintLater,
    copyPickPoint,
    clearPaintState,
    handleScan,
    handleMultiScan,
  };
}
