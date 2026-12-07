/**
 * App.tsx — Main workspace screen: map, sidebar, and review queue for one area.
 *
 * WHAT THIS FILE DOES
 * This is the top-level React page users see once they've picked an area on the
 * Choose Area screen. It lays out the sidebar (tools, review queue, layer
 * toggles) beside an interactive map. Reviewers use it to find missing buildings
 * on satellite imagery, run computer-vision (CV) scans, accept or reject
 * candidate footprints, paint buildings by hand, merge duplicates, and export
 * confirmed results.
 *
 * WHY IT EXISTS
 * Building-footprint data is often incomplete for a given place. This screen
 * turns map-based quality assurance into a repeatable workflow: scan an area →
 * review suggestions one by one → export a clean GeoPackage/GeoJSON for
 * downstream household-frame work. All decisions are saved to the backend so
 * work survives refresh. Originally built for Ann Arbor alone; now generic over
 * whichever area its `area` prop names (see `src/areas.ts`) — every backend
 * call already carries that area via `apiClient.ts`'s `X-CV-Area` header, so
 * this file needs the area only for map center/zoom.
 *
 * WHERE IT FITS
 * - Parent: `AreaApp` resolves `/:areaSlug`, calls `setApiArea`, and mounts
 *   this component (`key`ed by area slug, so switching areas remounts cleanly).
 * - Hooks: `useScanTools`, `useReviewQueue`, `useGridReview` own feature state.
 * - Sidebar panels: `ScanToolsPanel`, `EditFootprintsPanel`, `ReviewQueuePanel`,
 *   `LayersExportPanel` (+ nested `GridReviewPanel`).
 * - Child map: `FootprintMap` + `MapChrome` overlays; presentational props only.
 * - Routes (relative to this area): `/:areaSlug` workspace · `/:areaSlug/docs` ·
 *   `/:areaSlug/database` (lazy). App is never unmounted by the router while
 *   navigating between these three for the *same* area (see main.tsx) — only a
 *   different `areaSlug` (a different `key`) remounts it.
 * - APIs: `detectionsApi`, `scanApi`, `gridReviewApi`, etc. → review API :8001.
 *
 * BACKEND
 * Scanning and database work run in Python (`backend/pipeline/review_api.py`, port 8011).
 * This React file is the review client only.
 *
 * MAJOR AREAS (for non-technical readers)
 * 1. CV Scan — place squares or paint roofs; Python fetches NAIP and runs SAM 3.
 * 2. Review queue — accept (Y), reject (N), skip, undo, accept all.
 * 3. Layers — toggles, exports, study QA layers.
 * 4. Edit footprints — merge, split, erase.
 * 5. Grid Review Mode — section-by-section accuracy QA on the city grid.
 */
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import type { Feature, FeatureCollection } from "geojson";
import type { AreaConfig } from "./areas";
import FootprintMap from "./components/FootprintMap";
// Docs and Database are large, static, and rarely opened mid-review — code-split
// so the map route does not parse them on boot.
const DocumentationPage = lazy(() => import("./components/DocumentationPage"));
const DatabasePage = lazy(() => import("./components/DatabasePage"));
const ArcGisGuidePage = lazy(() => import("./components/ArcGisGuidePage"));
import MapChrome from "./components/MapChrome";
import AgentPanel from "./agent/AgentPanel";
import { AgentActionsProvider } from "./agent/AgentActionsProvider";
import { useAgentActions } from "./agent/useAgentActions";
import CoveragePanel from "./components/sidebar/CoveragePanel";
import { useCityLayers } from "./hooks/useCityLayers";
import DuplicateReviewPanel from "./components/sidebar/DuplicateReviewPanel";
import StudyLayersPanel from "./components/sidebar/StudyLayersPanel";
import EntrancePanel from "./components/sidebar/EntrancePanel";
import EditFootprintsPanel from "./components/sidebar/EditFootprintsPanel";
import JobsStrip from "./components/sidebar/JobsStrip";
import LayersExportPanel, { Toggle } from "./components/sidebar/LayersExportPanel";
import GridReviewActionsPanel from "./components/sidebar/GridReviewActionsPanel";
import ReviewQueuePanel from "./components/sidebar/ReviewQueuePanel";
import ScanToolsPanel from "./components/sidebar/ScanToolsPanel";
import MapWorkspaceShell from "./components/MapWorkspaceShell";
import MarketingLayout from "./layouts/MarketingLayout";
import {
  fetchApiHealth,
  fetchApiHealthInfo,
  fetchCoverageRemaining,
  fetchDetections,
  fetchDetectionStats,
  fetchDetectionSummaries,
  mergeDetectionStats,
  mergeDetections,
  eraseCircle,
  eraseDetections,
  undoErase,
  type DatabaseTarget,
  type DetectionStats,
} from "./lib/detectionsApi";
import { apiFetch, readApiErrorMessage } from "./lib/apiClient";
import { undoScan } from "./lib/scanApi";
import { runJob } from "./lib/jobsApi";
import {
  importConfirmedGeoJSON,
  readJsonFile,
  validateConfirmedExportJson,
  type ImportMode,
} from "./lib/importConfirmedGeoJSON";
import { fetchGridWithBuildings } from "./lib/gridReviewApi";
import {
  layerFetchPlan,
  viewportInside,
  type BBox,
  type LayerPlan,
} from "./lib/layerScope";
import { rebuildFrame } from "./lib/reviewApi";
import { useBatchScanFeed } from "./hooks/useBatchScanFeed";
import { useReviewQueue } from "./hooks/useReviewQueue";
import { useGridReview } from "./hooks/useGridReview";
import { useSharedSync } from "./hooks/useSharedSync";
import { useScanTools, type MapAction, type ReviewOps } from "./hooks/useScanTools";
import { useSidebarMode } from "./hooks/useSidebarMode";
import type { PlannedCircle, SelProps } from "./types";

/** Abort the in-flight request tracked by `ref` and return the signal for the next one. */
function replaceSignal(ref: { current: AbortController | null }): AbortSignal {
  ref.current?.abort();
  const controller = new AbortController();
  ref.current = controller;
  return controller.signal;
}

function scopeBBox(plan: LayerPlan): BBox | undefined {
  return plan.mode === "bbox" ? plan.bbox : undefined;
}

/** Remember whether the layer currently on screen is the whole table or one viewport. */
function rememberScope(plan: LayerPlan, ref: { current: BBox | null }) {
  if (plan.mode === "all") ref.current = null;
  else if (plan.mode === "bbox") ref.current = plan.bbox;
}

/**
 * Root application component — sidebar tools plus full-screen map.
 *
 * On mount, loads cheap detection counts, the review list, and the footprints in view.
 * Owns all scan, review, paint, merge, and export state; passes derived layers into
 * `FootprintMap`. Docs and Database are routes (/docs, /database) rendered
 * full-screen over the workspace; App stays mounted so review state survives.
 *
 * @param props.area - The resolved area (see `src/areas.ts`); drives map center/zoom.
 * @returns The complete Ann Arbor Footprints workspace UI (aside + map), or the
 * Documentation/Database page for this area.
 */
export default function App({ area }: { area: AreaConfig }) {
  // Area-relative routes keep the active review queue in memory when opening Docs or Database.
  const location = useLocation();
  const navigate = useNavigate();
  const cityLayers = useCityLayers();
  const [autoScan, setAutoScan] = useState(false);
  const autoScanning = useRef(false);
  const [availableModels, setAvailableModels] = useState(["sam3"]);
  const [splitTarget, setSplitTarget] = useState<number | null>(null);
  const [splitPoints, setSplitPoints] = useState<[number, number][]>([]);
  const [splitMessage, setSplitMessage] = useState("");
  const [splitting, setSplitting] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    void apiFetch("/api/models", { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) return;
        const data = await response.json() as { models?: string[] };
        if (Array.isArray(data.models) && data.models.length && !controller.signal.aborted)
          setAvailableModels(data.models);
      }).catch(() => {});
    return () => controller.abort();
  }, []);

  const showDocs = location.pathname === `/${area.slug}/docs`;
  const showDatabase = location.pathname === `/${area.slug}/database`;
  const showArcGis = location.pathname === `/${area.slug}/arcgis`;
  /** Collapse the left tools panel to give the map more room (esp. on smaller screens). */
  const [sidebarOpen, setSidebarOpen] = useState(true);
  /** Map assistant panel. */
  const [agentPanelOpen, setAgentPanelOpen] = useState(true);
  // Editing is opt-in: selecting a building must not open another panel.
  const [footprintEditorOpen, setFootprintEditorOpen] = useState(false);
  /** Live map viewport bbox for agent context snapshots. */
  const viewportBboxRef = useRef<[number, number, number, number] | null>(null);
  /** True when the review API failed a recent health fetch. */
  const [apiDown, setApiDown] = useState(false);
  /** Database location and write availability — from the last health check. */
  const [dbTarget, setDbTarget] = useState<DatabaseTarget | null>(null);
  /** Prefer large touch Accept/Reject over keyboard HUD on coarse pointers. */
  const [touchUi, setTouchUi] = useState(false);
  /** Fixed off — candidate layer hook reserved for Phase-3 fallback. */
  const showCandidates = false;

  // Layer-render state stays here rather than in useScanTools: the map layers,
  // the merge panel, the erase flows, and the review loop all read them.
  /** Incremented to force the map to repaint scan/unconfirmed layers. */
  const [scanVersion, setScanVersion] = useState(0);
  /** Layer toggle: show unconfirmed / scan-result footprints on the map. */
  const [showScan, setShowScan] = useState(false);
  const [showPaintApproval, setShowPaintApproval] = useState(true);
  const [gridScanning, setGridScanning] = useState(false);
  /** City area not yet covered by scans. */
  const showCoverageRemaining = false;
  const [coverageRemaining, setCoverageRemaining] = useState<FeatureCollection | null>(null);
  const [frameRebuildBusy, setFrameRebuildBusy] = useState(false);
  const [frameRebuildMsg, setFrameRebuildMsg] = useState<string | null>(null);

  // --- Persisted detection layers + aggregate stats from the backend ---
  /** Live counts of pending/confirmed/rejected detections from the API. */
  const [detStats, setDetStats] = useState<DetectionStats | null>(null);
  const [confirmed, setConfirmed] = useState<FeatureCollection | null>(null);
  /** Bumped when confirmed GeoJSON is re-fetched so FootprintMap reloads that layer. */
  const [confirmedVersion, setConfirmedVersion] = useState(0);
  const [showConfirmed, setShowConfirmed] = useState(false);
  /**
   * Viewport the confirmed layer is currently scoped to, or `null` for the whole
   * city. Once the city holds more confirmed buildings than
   * `LAYER_VIEWPORT_LIMIT`, shipping every polygon on each refresh costs more
   * than the reviewer can see, so we fetch only what is on screen.
   */
  const confirmedBboxRef = useRef<BBox | null>(null);
  /** Same idea for the yellow pending layer once that queue is large. */
  const pendingBboxRef = useRef<BBox | null>(null);
  const detStatsRef = useRef<DetectionStats | null>(null);
  detStatsRef.current = detStats;
  const confirmedAbortRef = useRef<AbortController | null>(null);
  const pendingAbortRef = useRef<AbortController | null>(null);
  /** Debounce full confirmed refresh during rapid review keypresses. */
  const detectionRefreshTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  /** Coalesce light HUD stats so held Y/N does not flood `/api/detection-stats`. */
  const lightStatsTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  /** Drop stale confirmed/stats responses when refreshes overlap. */
  const refreshLayersGenRef = useRef(0);
  /** Persistently show light-green cells finished by the confirmed-cell batch scanner. */
  const [showBatchScanDone, setShowBatchScanDone] = useState(false);
  /** Amber overlay: 400 m cells with ≥1 confirmed buildings (scan targets). */
  const [gridWithBuildings, setGridWithBuildings] = useState<FeatureCollection | null>(null);
  const [showGridWithBuildings, setShowGridWithBuildings] = useState(false);
  const showGridWithBuildingsRef = useRef(false);
  showGridWithBuildingsRef.current = showGridWithBuildings;
  /** Override fly-to for automated review queues (takes precedence over review focus). */
  const [aiFlyTarget, setAiFlyTarget] = useState<[number, number] | null>(null);
  /** Pending Upload JSON: parsed collection waiting for merge/overwrite choice. */
  const [importPending, setImportPending] = useState<{
    collection: unknown;
    fileName: string;
  } | null>(null);
  const [importMode, setImportMode] = useState<ImportMode>("merge");
  const [importBusy, setImportBusy] = useState(false);
  const [importMsg, setImportMsg] = useState<string | null>(null);
  /** Footprint ids selected for merge/delete (shift-click on map). */
  const [mergeIds, setMergeIds] = useState<number[]>([]);
  /** True during merge, erase-circle, or batch-delete API calls (disables buttons). */
  const [merging, setMerging] = useState(false);
  /**
   * Sync mirror of `merging` — set before the first await so a second click /
   * agent tool in the same frame cannot start a parallel erase/merge/undo.
   */
  const mergingRef = useRef(false);
  /** LIFO stack of circle-erase / scan actions for the unified Undo control. */
  const [mapActionStack, setMapActionStack] = useState<MapAction[]>([]);
  const MAP_ACTION_STACK_MAX = 10;
  const pushMapAction = useCallback((action: MapAction) => {
    setMapActionStack((prev) => [...prev, action].slice(-MAP_ACTION_STACK_MAX));
  }, []);
  const importFileRef = useRef<HTMLInputElement | null>(null);

  /**
   * Review loop (queue, verdicts, undo stack, Y/N/Space/U/A keys) — see
   * `hooks/useReviewQueue.ts`. App keeps the collaborators the hook cannot own:
   * the confirmed-layer refresh, the sidebar status line, layer repaints, and the
   * `busy` flag that suspends review keys while a scan/paint/merge rewrites the queue.
   */
  /**
   * Grid Review Mode (batch-scanned 400 m cells, progress in Postgres) — see
   * `hooks/useGridReview.ts`. Self-contained: nothing outside it writes grid state.
   */
  const {
    gridReviewEnabled,
    gridReviewLoading,
    gridSections,
    gridActiveId,
    gridSummary,
    gridFitBounds,
    gridFitVersion,
    gridBusy,
    gridLoadError,
    gridActionError,
    gridStatusVersion,
    syncGridStatuses,
    setGridReviewMode: setGridReviewModeRaw,
    onSelectGridSection,
    onFocusGridSection,
    onMarkGridSectionComplete,
    onMarkGridSectionAiReviewed,
    onUndoGridSectionComplete,
    onNextUnreviewedGridSection,
    onFlagCommunity,
    onMarkCommunityReviewed,
    onClearCommunity,
    onNextFlaggedGridSection,
    gridSectionStatus,
    gridCommunityStatus,
  } = useGridReview();

  const setGridReviewMode = useCallback(
    (enabled: boolean, opts?: { keepView?: boolean }) => {
      if (enabled) {
        setShowConfirmed(true);
        setShowBatchScanDone(false);
      }
      return setGridReviewModeRaw(enabled, opts);
    },
    [setGridReviewModeRaw],
  );

  /**
   * Scanning and reviewing depend on each other: a scan re-seeds the review
   * queue, and review keys must not fire mid-scan. `useScanTools` runs first and
   * hands `scanning`/`painting` forward by value; the review operations it needs
   * are read back through this ref, filled below once both hooks exist. Safe
   * because the scan handlers only read it inside async bodies at click time.
   */
  const reviewOpsRef = useRef<ReviewOps>({
    hydratePendingQueue: async () => {},
    refreshDetectionLayers: async () => {},
    appendScanFeatures: () => {},
    appendConfirmedFeatures: () => {},
  });

  /** CV scan / paint / point toolset — see `hooks/useScanTools.ts`. */
  const scan = useScanTools({
    getReviewOps: () => reviewOpsRef.current,
    bumpLayerVersions: () => {
      setScanVersion((v) => v + 1);
      setConfirmedVersion((v) => v + 1);
    },
    showScanLayer: () => setShowScan(true),
    showConfirmedLayer: () => setShowConfirmed(true),
    showPaintApprovalLayer: () => setShowPaintApproval(true),
    mergingRef,
    mapCenter: area.mapCenter,
    onMapAction: pushMapAction,
  });
  const {
    model,
    setModel,
    scanning,
    setScanning,
    scanningRef,
    paintingRef,
    painting,
    scanMsg,
    setScanMsg,
    paintMsg,
    scanCenter,
    scanSquarePlaced,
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
    runPaintLater,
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
    savePaintPreview,
    runMultiPoints,
    copyPickPoint,
    clearPaintState,
    handleScan,
  } = scan;

  const getPendingLayerScope = useCallback((): LayerPlan => {
    const stats = detStatsRef.current;
    return layerFetchPlan(stats ? stats.pending : null, viewportBboxRef.current);
  }, []);

  const review = useReviewQueue({
    scheduleDetectionRefresh: () => scheduleDetectionRefresh(),
    setStatusMessage: setScanMsg,
    bumpScanVersion: () => setScanVersion((v) => v + 1),
    showScanLayer: () => setShowScan(true),
    clearFlyOverride: () => setAiFlyTarget(null),
    busy: scanning || painting || merging,
    getPendingLayerScope,
    takePendingSignal: () => replaceSignal(pendingAbortRef),
  });
  // Destructured for readability at the ~80 call sites below; `review` itself is
  // passed to panels once they are extracted.
  const {
    scanFeatures,
    scanResults,
    scanExportResults,
    queue,
    qIndex,
    decisions,
    history,
    focused,
    reviewedCount,
    reviewActive,
    flyVersion,
    focusedRowRef,
    hydratePendingQueue,
    applyPendingSummaries,
    beginMapLayer,
    commitMapLayer,
    appendScanFeatures,
    focusRow,
    decideRow,
    decideFocused,
    skip,
    undo,
    decideAllRemaining,
    focusDetectionId,
    setDecisions,
    bumpFlyVersion,
  } = review;

  // Close the scan → review loop now that both hooks exist (see reviewOpsRef).
  reviewOpsRef.current = {
    hydratePendingQueue,
    refreshDetectionLayers: () => refreshDetectionLayers(),
    appendScanFeatures,
    appendConfirmedFeatures: (features) => {
      if (!features.length) return;
      refreshLayersGenRef.current += 1;
      setConfirmed((previous) => {
        const existing = previous?.features ?? [];
        const seen = new Set(existing.map((feature) => Number(feature.properties?.id)));
        return {
          type: "FeatureCollection",
          features: [...existing, ...features.filter((feature) => !seen.has(Number(feature.properties?.id)))],
        };
      });
      setConfirmedVersion((version) => version + 1);
    },
  };

  /**
   * Whether the current shift-selected footprints can be merged.
   * Requires ≥2 ids, all the same status (pending or confirmed).
   * Unknown ids (e.g. confirmed off-viewport) block merge instead of defaulting
   * to "confirmed", which previously enabled illegal mixed-status merges.
   */
  const mergeSelectionMeta = useMemo(() => {
    const statusById = new Map<number, string>();
    for (const f of scanFeatures) {
      const id = Number((f.properties as SelProps)?.id);
      if (!id) continue;
      statusById.set(id, String((f.properties as SelProps)?.status ?? "pending"));
    }
    for (const f of confirmed?.features ?? []) {
      const id = Number((f.properties as SelProps)?.id);
      if (!id) continue;
      statusById.set(id, String((f.properties as SelProps)?.status ?? "confirmed"));
    }
    for (const [idStr, decision] of Object.entries(decisions)) {
      statusById.set(Number(idStr), decision);
    }
    const statuses = new Set<string>();
    let unknown = false;
    for (const id of mergeIds) {
      const status = statusById.get(id);
      if (status == null) {
        unknown = true;
        break;
      }
      statuses.add(status);
    }
    return {
      canMerge:
        !unknown &&
        mergeIds.length >= 2 &&
        statuses.size === 1 &&
        (statuses.has("pending") || statuses.has("confirmed")),
      status: !unknown && statuses.size === 1 ? [...statuses][0] : null,
    };
  }, [mergeIds, scanFeatures, confirmed, decisions]);

  /**
   * Reload aggregate stats and the confirmed-buildings map layer from the API.
   * Side effect: bumps `confirmedVersion` so the map repaints.
   * Fail-closed: a null fetch keeps the previous layer/stats rather than blanking them.
   */
  async function refreshDetectionLayers() {
    const gen = ++refreshLayersGenRef.current;
    const signal = replaceSignal(confirmedAbortRef);
    const [stats, conf] = await Promise.all([
      fetchDetectionStats({ light: true, signal }),
      fetchDetections("confirmed", confirmedBboxRef.current ?? undefined, signal),
    ]);
    if (gen !== refreshLayersGenRef.current) return;
    if (stats) {
      const merged = mergeDetectionStats(detStatsRef.current, stats);
      detStatsRef.current = merged;
      setDetStats(merged);
    }
    if (conf) {
      setConfirmed(conf);
      setConfirmedVersion((v) => v + 1);
    }
  }

  /**
   * After rapid Y/N: light HUD stats after a short quiet period; full confirmed
   * layer after a longer debounce. Keeps the review keyboard loop free of
   * network waits without refetch storms.
   */
  function scheduleDetectionRefresh() {
    if (lightStatsTimerRef.current) clearTimeout(lightStatsTimerRef.current);
    lightStatsTimerRef.current = setTimeout(() => {
      lightStatsTimerRef.current = null;
      void fetchDetectionStats({ light: true }).then((stats) => {
        if (stats) setDetStats((prev) => mergeDetectionStats(prev, stats));
      });
    }, 120);
    if (detectionRefreshTimerRef.current) clearTimeout(detectionRefreshTimerRef.current);
    detectionRefreshTimerRef.current = setTimeout(() => {
      detectionRefreshTimerRef.current = null;
      void refreshDetectionLayers();
    }, 500);
  }

  /**
   * Download the current on-map scan results (post-decision filter) as a GeoJSON file.
   * Filename includes model id and timestamp. No API call — uses in-browser blob URL.
   */
  function downloadScanGeoJSON() {
    if (!scanExportResults || scanExportResults.features.length === 0) return;
    const blob = new Blob([JSON.stringify(scanExportResults, null, 2)], {
      type: "application/geo+json",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `footprints_${model}_${Date.now()}.geojson`;
    a.click();
    URL.revokeObjectURL(url);
  }

  /**
   * After the user picks a Download-JSON file: validate locally, then show
   * merge/overwrite choice (default merge) when the DB already has detections.
   */
  async function onImportFileSelected(file: File | null) {
    setImportMsg(null);
    if (!file) return;
    try {
      const parsed = await readJsonFile(file);
      validateConfirmedExportJson(parsed);
      const existing = detStats?.total ?? 0;
      setImportMode("merge");
      if (existing === 0) {
        // Empty DB — no conflict prompt needed; import as merge (insert all).
        await runConfirmedImport(parsed, "merge");
      } else {
        setImportPending({ collection: parsed, fileName: file.name });
      }
    } catch (e) {
      setImportPending(null);
      setImportMsg(e instanceof Error ? e.message : "Import failed");
    } finally {
      if (importFileRef.current) importFileRef.current.value = "";
    }
  }

  async function runConfirmedImport(collection: unknown, mode: ImportMode) {
    setImportBusy(true);
    setImportMsg(null);
    try {
      const result = await importConfirmedGeoJSON(collection, mode);
      await refresh();
      setImportMsg(
        `Imported ${result.imported} buildings (${result.inserted} new, ${result.updated} updated) · mode=${result.mode}`
      );
      setImportPending(null);
    } catch (e) {
      setImportMsg(e instanceof Error ? e.message : "Import failed");
    } finally {
      setImportBusy(false);
    }
  }
  /**
   * Initial and manual full reload: health, cheap counts, the review list, and
   * the polygons currently in view. Coverage stays on Recalculate.
   * Clears session decisions so the list matches the database after refresh.
   * Registered once on mount via `useEffect`.
   */
  const refresh = useCallback(async () => {
    // Shares the generation counter with refreshDetectionLayers: a full refresh
    // and a post-verdict layer refresh overlap constantly (health poll, import,
    // batch feed), and whichever response landed last used to win regardless of
    // which request started last.
    const gen = ++refreshLayersGenRef.current;
    const { ok: healthy, databaseTarget } = await fetchApiHealthInfo();
    setApiDown(!healthy);
    if (databaseTarget) setDbTarget(databaseTarget);
    if (!healthy) {
      // Fail closed: keep the last known queue / layers. Wiping the queue on a
      // blip discarded in-session verdicts.
      return;
    }
    // Drop stale DB-auth spam left in the Scan status line from an earlier
    // failed session so a recovered database does not keep showing libpq dumps.
    setScanMsg((prev) =>
      prev && /password authentication|multiple connection attempts failed/i.test(prev)
        ? null
        : prev
    );
    const [stats, summary] = await Promise.all([
      fetchDetectionStats({ light: true }),
      fetchDetectionSummaries("pending"),
    ]);
    if (gen !== refreshLayersGenRef.current) return;
    if (stats) {
      const merged = mergeDetectionStats(detStatsRef.current, stats);
      detStatsRef.current = merged;
      setDetStats(merged);
    }
    // `null` means the summary failed — same fail-closed rule as hydrate.
    if (summary) applyPendingSummaries(summary);

    const view = viewportBboxRef.current;
    const confirmedPlan = layerFetchPlan(stats ? stats.confirmed : null, view);
    const pendingCount = summary ? summary.length : stats ? stats.pending : null;
    const pendingPlan = layerFetchPlan(pendingCount, view);
    rememberScope(confirmedPlan, confirmedBboxRef);
    rememberScope(pendingPlan, pendingBboxRef);
    if (confirmedPlan.mode === "wait" && pendingPlan.mode === "wait") return;

    const confirmedSignal = confirmedPlan.mode === "wait" ? undefined : replaceSignal(confirmedAbortRef);
    const pendingSignal = pendingPlan.mode === "wait" ? undefined : replaceSignal(pendingAbortRef);
    const mapGen = pendingPlan.mode === "wait" ? 0 : beginMapLayer();
    const [conf, pendingFc] = await Promise.all([
      confirmedPlan.mode === "wait"
        ? null
        : fetchDetections("confirmed", scopeBBox(confirmedPlan), confirmedSignal),
      pendingPlan.mode === "wait"
        ? null
        : fetchDetections("pending", scopeBBox(pendingPlan), pendingSignal),
    ]);
    if (gen !== refreshLayersGenRef.current) return;
    if (conf) {
      setConfirmed(conf);
      setConfirmedVersion((v) => v + 1);
    }
    if (pendingFc) commitMapLayer(mapGen, (pendingFc.features ?? []) as Feature[]);
  }, [applyPendingSummaries, beginMapLayer, commitMapLayer]);

  /** Load all app data when the page first opens. */
  useEffect(() => {
    refresh();
  }, [refresh]);

  /** While the API is down, re-probe health so the banner clears without a full reload. */
  useEffect(() => {
    if (!apiDown) return;
    const id = window.setInterval(() => {
      void fetchApiHealth().then((ok) => {
        if (ok) void refresh();
      });
    }, 5000);
    return () => window.clearInterval(id);
  }, [apiDown, refresh]);

  /** Amber scan-target cells only while that layer is on — the payload walks every confirmed centroid. */
  useEffect(() => {
    if (!showGridWithBuildings) return;
    let cancelled = false;
    void (async () => {
      const fc = await fetchGridWithBuildings(1);
      if (!cancelled && fc) setGridWithBuildings(fc);
    })();
    return () => {
      cancelled = true;
    };
  }, [showGridWithBuildings]);

  /**
   * Track the overnight batch scanner — see `hooks/useBatchScanFeed.ts`.
   * Camera following is opt-in and stays off while a reviewer has the queue open,
   * so the map does not jump away mid-decision.
   */
  /** Confirmed layer + light HUD stats, without the expensive full stats. */
  const reloadConfirmedLight = useCallback(async () => {
    const gen = ++refreshLayersGenRef.current;
    const signal = replaceSignal(confirmedAbortRef);
    const gridPromise = showGridWithBuildingsRef.current
      ? fetchGridWithBuildings(1)
      : Promise.resolve(null);
    const [conf, stats, targets] = await Promise.all([
      fetchDetections("confirmed", confirmedBboxRef.current ?? undefined, signal),
      fetchDetectionStats({ light: true, signal }),
      gridPromise,
    ]);
    if (gen !== refreshLayersGenRef.current) return;
    if (conf) {
      setConfirmed(conf);
      setConfirmedVersion((v) => v + 1);
    }
    if (stats) {
      const merged = mergeDetectionStats(detStatsRef.current, stats);
      detStatsRef.current = merged;
      setDetStats(merged);
    }
    if (targets) setGridWithBuildings(targets);
  }, []);

  /** Pick up the other reviewer's confirms, rejects, scans, and finished cells. */
  useSharedSync({
    enabled: !apiDown,
    onDetectionsChanged: async () => {
      await Promise.all([
        reloadConfirmedLight(),
        hydratePendingQueue(false, { preserveDecisions: true }),
      ]);
    },
    onGridChanged: syncGridStatuses,
  });

  const { live: batchScanLive, doneCells: batchScanDoneFc } = useBatchScanFeed({
    onConfirmedChanged: reloadConfirmedLight,
    onPendingChanged: () => hydratePendingQueue(false, { preserveDecisions: true }),
    onMessage: setScanMsg,
    onFollowActiveCell: (lat, lng) => {
      setAiFlyTarget([lat, lng]);
      bumpFlyVersion();
    },
    followActiveCell: !reviewActive,
  });

  /**
   * Pan/zoom settled: re-scope layers that are too big to ship whole.
   * Below the limit the whole layer stays loaded so panning costs nothing.
   * The first report (map mount) only records the bbox when stats are not in
   * yet — `refresh` owns that first download so the two do not race.
   */
  const scanVisibleCell = async (bbox: BBox) => {
    if (autoScanning.current || scanningRef.current || paintingRef.current || mergingRef.current) return;
    autoScanning.current = true;
    scanningRef.current = true;
    setScanning(true);
    setScanMsg("Scanning the visible city cell. SAM 3 usually takes several minutes per cell.");
    try {
      const response = await apiFetch("/api/city-grid/scan-next", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ bbox }),
      });
      if (!response.ok) {
        setAutoScan(false);
        setScanMsg(await readApiErrorMessage(response));
        return;
      }
      const result = await response.json() as { cell_id: string | null };
      if (result.cell_id) {
        cityLayers.refresh();
        scheduleDetectionRefresh();
        void hydratePendingQueue(false, { preserveDecisions: true });
        setScanMsg("Visible city cell scanned.");
      } else {
        setScanMsg("No unscanned city cell in this view.");
      }
    } catch {
      setAutoScan(false);
      setScanMsg("City scan interrupted. Check coverage before retrying.");
    } finally {
      autoScanning.current = false;
      scanningRef.current = false;
      setScanning(false);
    }
  };
  const scanViewportRef = useRef(scanVisibleCell);
  scanViewportRef.current = scanVisibleCell;

  const scanGrid = async () => {
    if (gridScanning || scanningRef.current || paintingRef.current || mergingRef.current) return;
    setGridScanning(true);
    scanningRef.current = true;
    setScanning(true);
    setShowScan(true);
    setScanMsg("Scan Grid starting…");
    let lastSaved = -1;
    try {
      const outcome = await runJob<{ scanned_this_run: number; failed_this_run: number }>(
        "/jobs/scan-grid",
        {},
        {
          timeoutMs: 8 * 60 * 60 * 1000,
          onProgress: (job) => {
            const saved = job.progress?.scanned_this_run ?? 0;
            const failed = job.progress?.failed_this_run ?? 0;
            const cell = job.progress?.cell_id ? ` · ${job.progress.cell_id}` : "";
            setScanMsg(`Scan Grid — ${saved} cells saved${failed ? `, ${failed} failed` : ""}${cell}`);
            if (saved !== lastSaved) {
              lastSaved = saved;
              cityLayers.refresh();
              void hydratePendingQueue(false, { preserveDecisions: true });
            }
          },
        },
      );
      if (!outcome.ok) {
        setScanMsg(outcome.error ?? "Grid scan failed");
      } else {
        const saved = outcome.result?.scanned_this_run ?? 0;
        const failed = outcome.result?.failed_this_run ?? 0;
        setScanMsg(`Scan Grid finished — ${saved} cells saved${failed ? `, ${failed} failed` : ""}.`);
      }
      cityLayers.refresh();
      void hydratePendingQueue(false, { preserveDecisions: true });
    } finally {
      scanningRef.current = false;
      setScanning(false);
      setGridScanning(false);
    }
  };

  const onViewportChange = useCallback(
    async (bbox: BBox, zoom?: number) => {
      const previous = viewportBboxRef.current;
      viewportBboxRef.current = bbox;
      if (autoScan && previous && zoom != null && zoom >= 18 && previous.some((value, i) => value !== bbox[i])) {
        void scanViewportRef.current(bbox);
      }
      const stats = detStatsRef.current;
      if (!stats) return;

      const confirmedPlan = layerFetchPlan(stats.confirmed, bbox);
      const pendingPlan = layerFetchPlan(stats.pending, bbox);
      const confirmedNeeds =
        (confirmedPlan.mode === "bbox" && !viewportInside(confirmedBboxRef.current, bbox)) ||
        (confirmedPlan.mode === "all" && confirmedBboxRef.current !== null);
      const pendingNeeds =
        (pendingPlan.mode === "bbox" && !viewportInside(pendingBboxRef.current, bbox)) ||
        (pendingPlan.mode === "all" && pendingBboxRef.current !== null);
      if (!confirmedNeeds && !pendingNeeds) return;

      rememberScope(confirmedPlan, confirmedBboxRef);
      rememberScope(pendingPlan, pendingBboxRef);
      const gen = ++refreshLayersGenRef.current;
      const mapGen = pendingNeeds ? beginMapLayer() : 0;
      const confirmedSignal = confirmedNeeds ? replaceSignal(confirmedAbortRef) : undefined;
      const pendingSignal = pendingNeeds ? replaceSignal(pendingAbortRef) : undefined;
      const [conf, pendingFc] = await Promise.all([
        confirmedNeeds
          ? fetchDetections("confirmed", scopeBBox(confirmedPlan), confirmedSignal)
          : null,
        pendingNeeds
          ? fetchDetections("pending", scopeBBox(pendingPlan), pendingSignal)
          : null,
      ]);
      if (gen !== refreshLayersGenRef.current) return;
      if (confirmedNeeds && conf) {
        setConfirmed(conf);
        setConfirmedVersion((v) => v + 1);
      }
      if (pendingNeeds && pendingFc) {
        commitMapLayer(mapGen, (pendingFc.features ?? []) as Feature[]);
      }
    },
    [autoScan, beginMapLayer, commitMapLayer]
  );

  /** Touch / coarse-pointer devices get large Accept/Reject targets instead of the keyboard HUD. */
  useEffect(() => {
    const mq = window.matchMedia("(hover: none), (pointer: coarse)");
    const sync = () => setTouchUi(mq.matches);
    sync();
    mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);

  /**
   * Mark one or more detections as rejected (erase) via batch API.
   * Used by merge delete, erase-on-click, and circle erase flows.
   */
  const eraseFootprints = useCallback(
    async (ids: number[]): Promise<{ ok: boolean; error?: string }> => {
      // Also bail during scan/paint: erasing while those flows rewrite the queue
      // produces the same last-write-wins clobbering as keyboard decides.
      if (ids.length === 0) return { ok: true };
      if (mergingRef.current || scanningRef.current || paintingRef.current) {
        return { ok: false, error: "App is busy" };
      }
      mergingRef.current = true;
      setMerging(true);
      try {
        const result = await eraseDetections(ids);
        if (!result.ok) {
          setScanMsg(result.error);
          return result;
        }
        const removed = new Set(ids);
        setDecisions((d) => {
          const next = { ...d };
          for (const id of removed) next[id] = "rejected";
          return next;
        });
        setMergeIds((prev) => prev.filter((id) => !removed.has(id)));
        await hydratePendingQueue(false, { preserveDecisions: true });
        await refreshDetectionLayers();
        pushMapAction({ kind: "erase", ids: result.ids, eventIds: result.event_ids });
        setScanMsg(`Erased ${removed.size} footprint${removed.size === 1 ? "" : "s"}`);
        return { ok: true };
      } finally {
        mergingRef.current = false;
        setMerging(false);
      }
    },
    [hydratePendingQueue, pushMapAction, setDecisions, setScanMsg]
  );

  /**
   * Remove all footprints inside the current scan square(s) using a backend circle query.
   * Single mode: one square at `scanCenter`; multi mode: every planned square in sequence.
   */
  async function handleEraseCircle() {
    if (scanningRef.current || mergingRef.current || paintingRef.current) return;
    const targets: PlannedCircle[] = multiMode
      ? plannedCircles
      : [{ id: 0, center: scanCenter, radius: scanRadius }];
    if (multiMode && targets.length === 0) {
      setScanMsg("Place squares first, then Erase");
      return;
    }
    mergingRef.current = true;
    setMerging(true);
    setShowScan(true);
    setShowConfirmed(true);
    try {
      let erasedTotal = 0;
      const allIds: number[] = [];
      const allEventIds: number[] = [];
      let failedMsg: string | null = null;
      for (let i = 0; i < targets.length; i++) {
        const c = targets[i];
        if (targets.length > 1) {
          setScanMsg(`Erasing square ${i + 1} of ${targets.length}…`);
        } else {
          setScanMsg("Erasing footprints in square…");
        }
        const res = await eraseCircle(c.center, c.radius);
        if (!res.ok) {
          failedMsg = res.error;
          break;
        }
        erasedTotal += res.erased;
        allIds.push(...res.ids);
        allEventIds.push(...res.event_ids);
      }
      const removed = new Set(allIds);
      if (removed.size > 0) {
        setDecisions((d) => {
          const next = { ...d };
          for (const id of removed) next[id] = "rejected";
          return next;
        });
        setMergeIds((prev) => prev.filter((id) => !removed.has(id)));
      }
      if (multiMode && !failedMsg) setPlannedCircles([]);
      // Always re-sync even after partial failure so UI matches server rejects.
      await hydratePendingQueue(false, { preserveDecisions: true });
      await refreshDetectionLayers();
      setScanVersion((v) => v + 1);
      // A later failed square must not make earlier successful erases un-undoable.
      if (allIds.length > 0) {
        pushMapAction({ kind: "erase", ids: allIds, eventIds: allEventIds });
      }
      if (failedMsg) {
        setScanMsg(
          erasedTotal > 0
            ? `${failedMsg} (erased ${erasedTotal} before failure)`
            : failedMsg
        );
      } else {
        setScanMsg(
          erasedTotal === 0
            ? "No footprints found inside the square"
            : `Erased ${erasedTotal} footprint${erasedTotal === 1 ? "" : "s"} inside the square`
        );
      }
    } finally {
      mergingRef.current = false;
      setMerging(false);
    }
  }

  /**
   * Reverse the most recent circle erase or persisted scan (LIFO).
   * On failure the stack entry is put back so a prior action can still undo.
   */
  async function handleMapUndo() {
    if (scanningRef.current || mergingRef.current || paintingRef.current) return;
    const entry = mapActionStack[mapActionStack.length - 1];
    if (!entry) return;
    setMapActionStack((prev) => prev.slice(0, -1));
    mergingRef.current = true;
    setMerging(true);
    try {
      if (entry.kind === "erase") {
        const result = await undoErase(entry.eventIds);
        if (!result.ok) {
          setMapActionStack((prev) => [...prev, entry]);
          setScanMsg(result.error ?? "Undo erase failed");
          return;
        }
        const restored = new Set(entry.ids);
        setDecisions((d) => {
          const next = { ...d };
          for (const id of restored) delete next[id];
          return next;
        });
        await hydratePendingQueue(false, { preserveDecisions: true });
        await refreshDetectionLayers();
        setScanVersion((v) => v + 1);
        setScanMsg(
          `Restored ${entry.ids.length} footprint${entry.ids.length === 1 ? "" : "s"}`
        );
        return;
      }

      const res = await undoScan(entry.scanId);
      if (!res.ok) {
        setMapActionStack((prev) => [...prev, entry]);
        setScanMsg(res.error);
        return;
      }
      const removed = new Set(entry.detectionIds);
      if (removed.size > 0) {
        setDecisions((d) => {
          const next = { ...d };
          for (const id of removed) delete next[id];
          return next;
        });
        setMergeIds((prev) => prev.filter((id) => !removed.has(id)));
      }
      await hydratePendingQueue(false, { preserveDecisions: true });
      await refreshDetectionLayers();
      setScanVersion((v) => v + 1);
      if (showCoverageRemaining) {
        setCoverageRemaining(null);
        void refreshCoverage();
      }
      setScanMsg(
        res.removedDetections === 0
          ? "Undid scan (coverage cleared)"
          : `Undid scan — removed ${res.removedDetections} footprint${
              res.removedDetections === 1 ? "" : "s"
            }`
      );
    } finally {
      mergingRef.current = false;
      setMerging(false);
    }
  }

  /**
   * Circle-lasso finished: feed ids into the same mergeIds state as Shift+click.
   * replace = clear prior selection; add = union (Shift held during mouseup).
   */
  const onLassoSelect = useCallback((ids: number[], mode: "replace" | "add") => {
    if (ids.length === 0) {
      if (mode === "replace") setMergeIds([]);
      return;
    }
    setFootprintEditorOpen(true);
    setAgentPanelOpen(false);
    setMergeIds((prev) => {
      if (mode === "replace") return ids;
      const set = new Set(prev);
      for (const id of ids) set.add(id);
      return [...set].sort((a, b) => a - b);
    });
  }, []);

  /**
   * Map click handler for unconfirmed (scan) footprints.
   * Normal click: select for editing and focus in the review queue without flying.
   * Shift+click: toggle merge selection.
   * In point+erase mode: reject the clicked footprint immediately.
   */
  const onSelectDetection = useCallback(
    (p: SelProps, opts?: { shiftKey?: boolean }) => {
      const id = Number(p.id);
      if (!id) return;
      if (pointMode && eraseOnClick) {
        void eraseFootprints([id]);
        return;
      }
      if (opts?.shiftKey) {
        setMergeIds((prev) => {
          const set = new Set(prev);
          if (set.has(id)) set.delete(id);
          else set.add(id);
          return [...set].sort((a, b) => a - b);
        });
        return;
      }
      // Pending footprints from scans/paint must select just like confirmed
      // buildings, even when the reviewer has kept the creation tool active.
      setMergeIds([id]);
      setAiFlyTarget(null);
      focusDetectionId(id, { fly: false });
    },
    [pointMode, eraseOnClick, eraseFootprints, focusDetectionId]
  );

  /**
   * Map click handler for confirmed footprints.
   * Normal click selects that building for Delete / Edit.
   * Shift+click toggles it in a multi-select for merge.
   */
  const onSelectConfirmed = useCallback(
    (p: SelProps, opts?: { shiftKey?: boolean }) => {
      const id = Number(p.id);
      if (!id) return;
      if (pointMode && eraseOnClick) {
        void eraseFootprints([id]);
        return;
      }
      if (opts?.shiftKey) {
        setMergeIds((prev) => {
          const set = new Set(prev);
          if (set.has(id)) set.delete(id);
          else set.add(id);
          return [...set].sort((a, b) => a - b);
        });
        return;
      }
      setMergeIds([id]);
    },
    [pointMode, eraseOnClick, eraseFootprints]
  );

  /**
   * Combine shift-selected footprints into one polygon via the merge API.
   * Side effects: removes merged ids from queue decisions, selects the new merged id.
   */
  async function mergeSelected() {
    if (!mergeSelectionMeta.canMerge || mergingRef.current) return;
    mergingRef.current = true;
    setMerging(true);
    try {
      const res = await mergeDetections(mergeIds);
      if (!res.ok) {
        setScanMsg(res.error);
        return;
      }
      const removed = new Set(res.rejected_ids);
      setDecisions((d) => {
        const next = { ...d };
        for (const id of removed) delete next[id];
        return next;
      });
      setMergeIds([res.merged_id]);
      await hydratePendingQueue(false, { preserveDecisions: true });
      await refreshDetectionLayers();
      setScanMsg(
        `Merged ${mergeIds.length} footprints → #${res.merged_id}` +
          (mergeSelectionMeta.status === "confirmed" ? " (confirmed layer)" : "")
      );
    } finally {
      mergingRef.current = false;
      setMerging(false);
    }
  }

  /** Delete all currently selected footprint ids (merge panel → Delete). */
  async function deleteSelected() {
    await eraseFootprints(mergeIds);
  }

  /** Number of unconfirmed features currently shown on the map (after decision filter). */
  const scanCount = scanExportResults?.features.length ?? 0;

  // Which group of sidebar panels is showing. Jumps to Review when a scan lands.
  const { mode: sidebarMode, setMode: setSidebarMode } = useSidebarMode(queue.length);

  // Leaving Review for Layers: flush any pending confirmed refresh so exports match.
  useEffect(() => {
    if (sidebarMode !== "layers") return;
    if (lightStatsTimerRef.current) {
      clearTimeout(lightStatsTimerRef.current);
      lightStatsTimerRef.current = null;
    }
    if (detectionRefreshTimerRef.current) {
      clearTimeout(detectionRefreshTimerRef.current);
      detectionRefreshTimerRef.current = null;
      void refreshDetectionLayers();
    }
  }, [sidebarMode]);

  /** Drop pending debounced refreshes when App unmounts (area switch / HMR). */
  useEffect(() => {
    return () => {
      if (detectionRefreshTimerRef.current) {
        clearTimeout(detectionRefreshTimerRef.current);
        detectionRefreshTimerRef.current = null;
      }
      if (lightStatsTimerRef.current) {
        clearTimeout(lightStatsTimerRef.current);
        lightStatsTimerRef.current = null;
      }
    };
  }, []);

  /**
   * Ask for the full stats, including the coverage union the polling endpoint
   * skips. Explicit because it is the one query that scans every stored scan
   * footprint, and nobody wants that on a 2.5-second timer.
   */
  const [coverageBusy, setCoverageBusy] = useState(false);
  const refreshCoverage = useCallback(async () => {
    setCoverageBusy(true);
    try {
      const [stats, remaining] = await Promise.all([
        fetchDetectionStats(),
        fetchCoverageRemaining(),
      ]);
      if (stats) setDetStats((prev) => mergeDetectionStats(prev, stats));
      if (remaining) setCoverageRemaining(remaining);
    } finally {
      setCoverageBusy(false);
    }
  }, []);

  // Lazy-load remaining-coverage polygons the first time the overlay is enabled.
  useEffect(() => {
    if (!showCoverageRemaining || coverageRemaining) return;
    void fetchCoverageRemaining().then((fc) => {
      if (fc) setCoverageRemaining(fc);
    });
  }, [showCoverageRemaining, coverageRemaining]);

  const onRebuildFrame = useCallback(async () => {
    setFrameRebuildBusy(true);
    setFrameRebuildMsg(null);
    try {
      const res = await rebuildFrame();
      if (!res.ok) {
        setFrameRebuildMsg(res.error || "Frame rebuild failed");
        return;
      }
      const strata = res.by_stratum
        ? Object.entries(res.by_stratum)
            .map(([k, v]) => `${k}: ${v}`)
            .join(", ")
        : "";
      setFrameRebuildMsg(
        `Frame rebuilt — ${res.total?.toLocaleString() ?? "?"} households${
          strata ? ` (${strata})` : ""
        }. Drift: ${res.drift?.missing_from_frame ?? 0} missing / ${
          res.drift?.stale_in_frame ?? 0
        } stale.`,
      );
    } finally {
      setFrameRebuildBusy(false);
    }
  }, []);

  const agentRefresh = useCallback(async () => {
    await Promise.all([
      refreshDetectionLayers(),
      hydratePendingQueue(false, { preserveDecisions: true }),
    ]);
  }, [hydratePendingQueue]);

  const selectGridCellForAgent = useCallback(
    (cellId: string) => {
      const feat = gridSections?.features.find((f) => String(f.properties?.id) === cellId);
      if (feat?.properties) {
        onSelectGridSection(feat.properties as Record<string, unknown>);
      }
    },
    [gridSections, onSelectGridSection],
  );

  /**
   * Select mode must work even when another Leaflet layer (for example a building
   * outline) receives the pointer event first. Grid cells include their bbox in
   * properties, so choose the containing yellow or purple cell from the click
   * coordinates instead of relying only on the visible grid polygon's handler.
   */
  const handleMapToolClick = useCallback(
    (lat: number, lng: number) => {
      if (splitTarget !== null) {
        setSplitPoints((points) => points.length === 2 ? [[lat, lng]] : [...points, [lat, lng]]);
        return;
      }
      if (selectMode) {
        const cell = gridSections?.features.find((feature) => {
          const props = feature.properties as Record<string, unknown> | null;
          // Any cell can be revisited, including green cells returned to automated review.
          if (!props) return false;
          const west = Number(props.west);
          const south = Number(props.south);
          const east = Number(props.east);
          const north = Number(props.north);
          return (
            [west, south, east, north].every(Number.isFinite) &&
            lng >= west &&
            lng <= east &&
            lat >= south &&
            lat <= north
          );
        });
        if (cell?.properties) onSelectGridSection(cell.properties as Record<string, unknown>);
        return;
      }
      if (mapTool === "click" || circleSelectMode) return;
      onScanCenter(lat, lng);
    },
    [splitTarget, selectMode, mapTool, circleSelectMode, gridSections, onSelectGridSection, onScanCenter],
  );

  const cancelSplit = () => {
    setSplitTarget(null);
    setSplitPoints([]);
    setSplitMessage("");
  };

  const saveSplit = async () => {
    if (splitTarget === null || splitPoints.length !== 2 || splitting) return;
    const feature = [...scanFeatures, ...(confirmed?.features ?? [])]
      .find((candidate) => Number(candidate.properties?.id) === splitTarget);
    const latest = feature?.properties?.revision;
    setSplitting(true);
    setSplitMessage("");
    try {
      const response = await apiFetch("/api/detections/" + splitTarget + "/split", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          line: splitPoints.map(([lat, lng]) => [lng, lat]),
          expected_revision: typeof latest === "string" ? latest : undefined,
        }),
      });
      if (!response.ok) {
        setSplitMessage(await readApiErrorMessage(response));
        return;
      }
      cancelSplit();
      setMergeIds([]);
      scheduleDetectionRefresh();
      void hydratePendingQueue(false, { preserveDecisions: true });
      setScanMsg("Split saved.");
    } catch {
      setSplitMessage("Could not confirm the split. Refresh before retrying.");
    } finally {
      setSplitting(false);
    }
  };

  const agentActions = useAgentActions({
    model,
    setScanning,
    scanningRef,
    paintingRef,
    mergingRef,
    scanCenter,
    scanRadius,
    setScanCenter,
    setScanRadius,
    setPlannedCircles,
    setActiveScanCircle,
    selectTool,
    setGridReviewMode,
    selectGridCell: selectGridCellForAgent,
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
    bumpScanVersion: () => setScanVersion((v) => v + 1),
    showScanLayer: () => setShowScan(true),
    setScanMsg,
  });

  const agentContextSource = useMemo(
    () => ({
      mapTool,
      scanCenter,
      scanRadius,
      plannedCircles,
      activeScanCircle,
      mergeIds,
      focusedDetectionId: focused && !decisions[focused.id] ? focused.id : null,
      viewportBbox: viewportBboxRef.current,
      gridActiveCellId: gridActiveId,
      gridReviewEnabled,
      showScan,
      showConfirmed,
      showGridWithBuildings,
      queueLength: queue.length,
      busy: scanning || painting || merging,
      detStats,
    }),
    [
      mapTool,
      scanCenter,
      scanRadius,
      plannedCircles,
      activeScanCircle,
      mergeIds,
      focused,
      decisions,
      gridActiveId,
      gridReviewEnabled,
      showScan,
      showConfirmed,
      showGridWithBuildings,
      queue.length,
      scanning,
      painting,
      merging,
      detStats,
    ],
  );

  if (showDocs) {
    return (
      <MarketingLayout mapPath={`/${area.slug}`}>
        <Suspense
          fallback={
            <div className="docs-page docs-loading">
              <div className="loading-pulse" aria-hidden="true" />
              <p>Loading documentation…</p>
            </div>
          }
        >
          <DocumentationPage onClose={() => navigate(`/${area.slug}`)} />
        </Suspense>
      </MarketingLayout>
    );
  }

  if (showDatabase) {
    return (
      <MarketingLayout mapPath={`/${area.slug}`}>
        <Suspense
          fallback={
            <div className="docs-page docs-loading">
              <div className="loading-pulse" aria-hidden="true" />
              <p>Loading database…</p>
            </div>
          }
        >
          <DatabasePage
            onClose={() => navigate(`/${area.slug}`)}
            onAfterGdbDownload={() => navigate(`/${area.slug}/arcgis`)}
            initialSection={location.hash === "#activity" ? "activity" : "confirmed"}
          />
        </Suspense>
      </MarketingLayout>
    );
  }

  if (showArcGis) {
    return (
      <MarketingLayout mapPath={`/${area.slug}`}>
        <Suspense
          fallback={
            <div className="docs-page docs-loading">
              <div className="loading-pulse" aria-hidden="true" />
              <p>Loading ArcGIS guide…</p>
            </div>
          }
        >
          <ArcGisGuidePage
            areaLabel={area.label}
            areaSlug={area.slug}
            onClose={() => navigate(`/${area.slug}`)}
            onDownloadAgain={() => {
              navigate(`/${area.slug}`);
              setSidebarMode("layers");
            }}
          />
        </Suspense>
      </MarketingLayout>
    );
  }

  return (
    <AgentActionsProvider actions={agentActions}>
      <MapWorkspaceShell
        areaSlug={area.slug}
        areaLabel={area.label}
        panelOpen={sidebarOpen}
        onTogglePanel={() => setSidebarOpen((open) => !open)}
        sidebarMode={sidebarMode}
        setSidebarMode={setSidebarMode}
        modeBadges={{
          scan: null,
          review: queue.length - reviewedCount,
          layers: null,
        }}
        onOpenDatabase={() => navigate(`/${area.slug}/database`)}
        onOpenArcGis={() => navigate(`/${area.slug}/arcgis`)}
        onOpenDocs={() => navigate(`/${area.slug}/docs`)}
        agentOpen={agentPanelOpen}
        footprintEditorOpen={footprintEditorOpen}
        panel={
          <>
        <button
          type="button"
          className="btn footprint-editor-toggle nav-primary"
          aria-expanded={footprintEditorOpen}
          aria-controls="footprint-editor"
          onClick={() => {
            if (!footprintEditorOpen) {
              setShowScan(true);
              setShowConfirmed(true);
            }
            setFootprintEditorOpen(!footprintEditorOpen);
          }}
        >
          Edit footprints: {footprintEditorOpen ? "ON" : "OFF"}
        </button>

        <div
          className={`body mode-panel`}
          id={`mode-panel-${sidebarMode}`}
          role="tabpanel"
          aria-labelledby={`mode-tab-${sidebarMode}`}
        >
          {sidebarMode === "scan" && (
          <>
          <div className="card">
            {availableModels.length > 1 && <label className="toggle">Footprint model
              <select value={model} onChange={(event) => setModel(event.target.value)}>
                {availableModels.map((value) => <option key={value} value={value}>{value === "sam3" ? "SAM 3" : value === "sampolybuild" ? "SAMPolyBuild" : value}</option>)}
              </select>
            </label>}
            <Toggle label="Scan one new cell after moving the map" checked={autoScan} onChange={setAutoScan} />
            {autoScan && <p className="hint">Zoom to street level and pan to scan an unscanned cell in view.</p>}
          </div>
          <EntrancePanel />
          <ScanToolsPanel
            queueLength={queue.length}
            mapTool={mapTool}
            multiMode={multiMode}
            scanning={scanning}
            painting={painting}
            merging={merging}
            selectTool={(tool) => {
              selectTool(tool);
              if (tool === "circle" || tool === "click") setShowConfirmed(true);
              if (tool === "click") {
                setShowScan(true);
                setFootprintEditorOpen(true);
                setAgentPanelOpen(false);
              }
              // Select-cell needs the shared grid, so turn it on, but leave the
              // map where the reviewer is: they pick a yellow cell right here.
              if (tool === "select" && (!gridReviewEnabled || gridLoadError)) {
                void setGridReviewMode(true, { keepView: true });
              }
            }}
            pickPoint={pickPoint}
            clearPickPoint={clearPickPoint}
            copyPickPoint={() => void copyPickPoint()}
            copiedMsg={copiedMsg}
            eraseOnClick={eraseOnClick}
            setEraseOnClick={setEraseOnClick}
            multiPoints={multiPoints}
            setMultiPoints={setMultiPoints}
            runMultiPoints={() => void runMultiPoints()}
            paintLaterPoints={paintLaterPoints}
            removePaintLaterPin={(id) => void removePaintLaterPin(id)}
            runPaintLater={() => void runPaintLater()}
            clearPaintState={clearPaintState}
            paintMsg={paintMsg}
            paintPreview={paintPreview}
            savePaintPreview={() => void savePaintPreview()}
            scanRadius={scanRadius}
            setScanRadius={setScanRadius}
            scanCenter={scanCenter}
            plannedCircles={plannedCircles}
            setPlannedCircles={setPlannedCircles}
            handleScan={handleScan}
            handleEraseCircle={() => void handleEraseCircle()}
            handleMapUndo={() => void handleMapUndo()}
            canUndoMapAction={mapActionStack.length > 0}
            scanMsg={scanMsg}
            scanCount={scanCount}
            downloadScanGeoJSON={downloadScanGeoJSON}
            gridReviewEnabled={gridReviewEnabled}
            gridReviewLoading={gridReviewLoading}
            gridActionError={gridActionError}
            gridActiveId={gridActiveId}
            gridBusy={gridBusy}
            gridSectionStatus={gridSectionStatus}
            onOpenGridActions={() => setFootprintEditorOpen(true)}
            onFocusGridSection={onFocusGridSection}
            onUndoGridSectionComplete={() => void onUndoGridSectionComplete()}
            gridScanning={gridScanning}
            onScanGrid={() => void scanGrid()}
          />
          </>
          )}
          {sidebarMode === "scan" && <JobsStrip />}

          {sidebarMode === "review" && (
          <>
          <ReviewQueuePanel
            queue={queue}
            qIndex={qIndex}
            decisions={decisions}
            reviewedCount={reviewedCount}
            reviewActive={reviewActive}
            historyLength={history.length}
            focusedRowRef={focusedRowRef}
            focusRow={focusRow}
            decideRow={(row, d) => void decideRow(row, d)}
            decideAllRemaining={(d) => void decideAllRemaining(d)}
            undo={() => void undo()}
          />

          {queue.length === 0 && (
            <div className="empty-state empty-mode fade-rise">
              <p className="empty-state-title">Nothing to review yet</p>
              <p className="empty-state-hint">
                Run a scan from the Scan tab — results land here automatically for accept / reject.
              </p>
            </div>
          )}
          </>
          )}

          {sidebarMode === "layers" && (
          <>
          <CoveragePanel
            stats={detStats}
            refreshing={coverageBusy}
            onRefresh={() => void refreshCoverage()}
          />

          <StudyLayersPanel layers={cityLayers} />
          <DuplicateReviewPanel view={() => viewportBboxRef.current} onChoose={(pair) => {
            cancelSplit();
            setMergeIds([pair.left_id, pair.right_id]);
            setShowConfirmed(true);
            setShowScan(true);
            setFootprintEditorOpen(true);
            setAiFlyTarget([pair.lat, pair.lng]);
            bumpFlyVersion();
          }} />
          <LayersExportPanel
            detStats={detStats}
            showPaintApproval={showPaintApproval}
            setShowPaintApproval={setShowPaintApproval}
            paintApprovalCount={
              scanResults?.features.filter((feature) => (
                (feature.properties as { model?: string } | null)?.model === "paint"
              )).length ?? 0
            }
            showConfirmed={showConfirmed}
            setShowConfirmed={setShowConfirmed}
            batchScanDoneCount={batchScanDoneFc?.features.length ?? null}
            gridReviewEnabled={gridReviewEnabled}
            setGridReviewMode={(v) => void setGridReviewMode(v)}
            gridReviewLoading={gridReviewLoading}
            gridLoadError={gridLoadError}
            gridActionError={gridActionError}
            gridActiveId={gridActiveId}
            gridBusy={gridBusy}
            gridSummary={gridSummary}
            gridSectionStatus={gridSectionStatus}
            onOpenGridActions={() => setFootprintEditorOpen(true)}
            onFocusGridSection={onFocusGridSection}
            onUndoGridSectionComplete={() => void onUndoGridSectionComplete()}
            onNextUnreviewedGridSection={() => void onNextUnreviewedGridSection()}
            onNextFlaggedGridSection={onNextFlaggedGridSection}
            importFileRef={importFileRef}
            importBusy={importBusy}
            importMsg={importMsg}
            importPending={importPending}
            setImportPending={setImportPending}
            importMode={importMode}
            setImportMode={setImportMode}
            onImportFileSelected={(file) => void onImportFileSelected(file)}
            runConfirmedImport={(collection, mode) => void runConfirmedImport(collection, mode)}
            frameRebuildBusy={frameRebuildBusy}
            frameRebuildMsg={frameRebuildMsg}
            onRebuildFrame={() => void onRebuildFrame()}
            onAfterGdbDownload={() => navigate(`/${area.slug}/arcgis`)}
          />
          </>
          )}
        </div>
          </>
        }
        map={
      <main className={`map-wrap${pointMode || multiPointMode ? " point-mode" : ""}${paintMode ? " paint-mode" : ""}${circleSelectMode ? " circle-select-mode" : ""}${mapTool === "click" ? " click-mode" : ""}`}>
        <MapChrome
          sidebarCollapsed={!sidebarOpen}
          onShowSidebar={() => setSidebarOpen(true)}
          agentPanelCollapsed={!agentPanelOpen || footprintEditorOpen}
          onShowAgentPanel={() => {
            setFootprintEditorOpen(false);
            setAgentPanelOpen(true);
          }}
          apiDown={apiDown}
          localDatabase={dbTarget?.kind === "local" && !dbTarget.writes_allowed}
          onRetry={() => void refresh()}
          reviewedCount={reviewedCount}
          queueLength={queue.length}
          reviewActive={reviewActive}
          touchUi={touchUi}
          canDecideFocused={Boolean(focused && !decisions[focused.id])}
          onDecideFocused={(d) => void decideFocused(d)}
          onSkip={skip}
          onUndo={() => void undo()}
          canUndo={history.length > 0}
        />

        {/* Map receives derived layers, scan placement, review focus, and all click callbacks. */}
        <FootprintMap
          center={area.mapCenter}
          zoom={area.mapZoom}
          showCandidates={showCandidates}
          showCoverageRemaining={showCoverageRemaining}
          showScan={showScan}
          showPaintApproval={showPaintApproval}
          paintLaterPoints={paintLaterMode ? paintLaterPoints : []}
          showConfirmed={showConfirmed}
          showGridReview={gridReviewEnabled}
          showGridDone={showBatchScanDone}
          gridDone={batchScanDoneFc}
          splitPoints={splitPoints}
          cityBoundary={cityLayers.boundary}
          cityGrid={cityLayers.showGrid ? cityLayers.grid : null}
          showGridWithBuildings={showGridWithBuildings}
          gridWithBuildings={gridWithBuildings}
          gridReviewSections={gridSections}
          gridReviewStyleKey={`${gridSummary?.complete ?? 0}:${gridSummary?.community_flagged ?? 0}:${gridSummary?.community_reviewed ?? 0}:${gridActiveId ?? ""}:${gridStatusVersion}:${selectMode && !footprintEditorOpen ? "select" : "map"}`}
          gridActiveCellId={gridActiveId}
          candidates={null}
          coverageRemaining={coverageRemaining}
          scanResults={scanResults}
          confirmed={confirmed}
          scanCenter={scanCenter}
          scanRadius={scanRadius}
          plannedCircles={multiMode ? plannedCircles : []}
          activeScanCircle={
            activeScanCircle ??
            (batchScanLive?.active &&
            Number.isFinite(batchScanLive.active.lat) &&
            Number.isFinite(batchScanLive.active.lng)
              ? {
                  id: -9001,
                  center: [batchScanLive.active.lat, batchScanLive.active.lng],
                  radius: batchScanLive.active.radius_m || 200,
                }
              : null)
          }
          hidePlacementCircle={mapTool !== "single" || !scanSquarePlaced}
          hoverRadius={
            // Show square preview under the pointer only when placing scan squares (not while busy).
            ((mapTool === "single" && scanSquarePlaced) || multiMode) && !scanning && !merging ? scanRadius : null
          }
          pickPoint={pickPoint}
          multiPoints={multiPointMode ? multiPoints : []}
          paintClick={paintClick}
          paintPreview={paintPreview}
          candidatesVersion={0}
          scanVersion={scanVersion}
          confirmedVersion={confirmedVersion}
          selectedId={null}
          mergeSelectedIds={mergeIds}
          focusedDetectionId={focused && !decisions[focused.id] ? focused.id : null}
          flyTarget={aiFlyTarget ?? (focused ? [focused.lat, focused.lng] : null)}
          flyVersion={flyVersion}
          fitBoundsTarget={gridReviewEnabled ? gridFitBounds : null}
          fitBoundsVersion={gridFitVersion}
          onSelectGridSection={onSelectGridSection}
          onSelectCandidate={() => {}}
          onSelectDetection={onSelectDetection}
          onSelectConfirmed={onSelectConfirmed}
          onScanCenter={handleMapToolClick}
          onLassoSelect={onLassoSelect}
          circleSelectEnabled={circleSelectMode}
          // While editing, building clicks select footprints; empty-map clicks
          // still pick grid cells through handleMapToolClick.
          gridSelectEnabled={selectMode && !footprintEditorOpen}
          layoutKey={(sidebarOpen ? 1 : 0) + (agentPanelOpen ? 2 : 0) + (footprintEditorOpen ? 4 : 0)}
          detectionStatusById={decisions}
          onViewportChange={onViewportChange}
        />
      </main>
        }
        footprintEditor={
      footprintEditorOpen ? (
        <aside id="footprint-editor" className="footprint-editor" aria-label="Edit footprints">
          <header className="agent-header">
            <h2>Edit footprints</h2>
            <button
              type="button"
              className="sidebar-hide-btn"
              aria-label="Close footprint editor"
              onClick={() => { cancelSplit(); setFootprintEditorOpen(false); }}
            >
              ×
            </button>
          </header>
          <div className="footprint-editor-body">
            <EditFootprintsPanel
              mergeIds={mergeIds}
              canMerge={mergeSelectionMeta.canMerge}
              status={mergeSelectionMeta.status}
              merging={merging}
              onMerge={() => void mergeSelected()}
              onDelete={() => void deleteSelected()}
              onClear={() => { cancelSplit(); setMergeIds([]); }}
            />
            <section className="card">
              {splitTarget === null ? <button type="button" className="btn"
                disabled={mergeIds.length !== 1 || merging}
                onClick={() => { setSplitTarget(mergeIds[0]); setSplitPoints([]); }}>Split selected footprint</button>
                : <>
                  <p className="hint">Click two points outside footprint #{splitTarget} to draw a line through it.</p>
                  <div className="btn-row">
                    <button type="button" className="btn" disabled={splitPoints.length !== 2 || splitting} onClick={() => void saveSplit()}>Save split</button>
                    <button type="button" className="btn" disabled={splitting} onClick={cancelSplit}>Cancel split</button>
                  </div>
                </>}
              {splitMessage && <p role="alert">{splitMessage}</p>}
            </section>
            {gridReviewEnabled && (
              <GridReviewActionsPanel
                activeId={gridActiveId}
                status={gridSectionStatus(gridActiveId)}
                communityStatus={gridCommunityStatus(gridActiveId)}
                busy={gridBusy}
                loading={gridReviewLoading}
                loadError={gridLoadError}
                actionError={gridActionError}
                onMarkComplete={() => void onMarkGridSectionComplete()}
                onMarkAiReviewed={() => void onMarkGridSectionAiReviewed()}
                onFlagCommunity={() => void onFlagCommunity()}
                onMarkCommunityReviewed={() => void onMarkCommunityReviewed()}
                onClearCommunity={() => void onClearCommunity()}
              />
            )}
          </div>
        </aside>
      ) : null}
        agent={
      <AgentPanel
        contextSource={agentContextSource}
        onCollapse={() => setAgentPanelOpen(false)}
        onRefresh={() => void agentRefresh()}
      />
        }
      />
    </AgentActionsProvider>
  );
}
