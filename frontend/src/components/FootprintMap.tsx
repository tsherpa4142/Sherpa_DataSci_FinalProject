import { gridCellPaint } from "../lib/gridCellStyle";
import { gridReviewState } from "../lib/gridReviewApi";
/** Draw the imagery, footprints and review grid. A footprint takes selection priority when it overlaps a grid cell. */

import { memo, useEffect, useMemo, useRef, useState } from "react";
import {
  Circle,
  CircleMarker,
  GeoJSON,
  Polyline,
  MapContainer,
  Pane,
  Rectangle,
  TileLayer,
  AttributionControl,
  ZoomControl,
  useMap,
  useMapEvents,
} from "react-leaflet";
import type { LatLng, LatLngBoundsExpression } from "leaflet";
import { DomEvent } from "leaflet";
import type { Feature, FeatureCollection, Geometry, LineString } from "geojson";
import type { LeafletMouseEvent, Layer, PathOptions } from "leaflet";
import type { CityGrid } from "../hooks/useCityLayers";
import StyledGeoJSON from "./map/StyledGeoJSON";
import MapScale from "./map/MapScale";
import { FlyTo, FitBounds } from "./map/MapNavigation";
import { computeScanStyleTouchIds } from "../lib/mapStyleTouch";
import {
  CONFIRMED_COLOR,
  FOCUS_COLOR,
  MAP_CENTER,
  MAP_MAX_NATIVE_ZOOM,
  MAP_MAX_ZOOM,
  MAP_ZOOM,
  PAINT_COLOR,
  SATELLITE_ATTRIBUTION,
  SATELLITE_TILES,
  SCAN_COLOR,
  STATUS_COLORS,
} from "../config";
import { idsIntersectingCircle } from "../lib/circleSelect";

/**
 * Convert a center point and radius into a square bounding box for Leaflet.
 *
 * Uses a simple meters-to-degrees approximation (111320 m/° latitude; longitude
 * scaled by cos(latitude)).
 *
 * @param center - `[lat, lng]` center of the scan square.
 * @param radiusM - Half-width of the square in meters (center ± radius).
 * @returns Leaflet bounds `[[south, west], [north, east]]`.
 */
function squareBounds(
  center: [number, number],
  radiusM: number
): LatLngBoundsExpression {
  const [lat, lng] = center;
  const dLat = radiusM / 111320;
  const dLng = radiusM / (111320 * Math.cos((lat * Math.PI) / 180));
  return [
    [lat - dLat, lng - dLng],
    [lat + dLat, lng + dLng],
  ];
}

/**
 * Non-interactive dashed rectangle that follows the pointer during scan placement.
 *
 * @param props.radius - Scan radius in meters; hidden when ≤ 0 or mouse left map.
 * @returns Rectangle overlay or null.
 * @dependencies useMapEvents (react-leaflet) for mousemove/mouseout.
 */
function HoverSquare({ radius }: { radius: number }) {
  const [pos, setPos] = useState<[number, number] | null>(null);
  useMapEvents({
    mousemove(e: LeafletMouseEvent) {
      setPos([e.latlng.lat, e.latlng.lng]);
    },
    mouseout() {
      setPos(null);
    },
  });
  if (!pos || radius <= 0) return null;
  return (
    <Rectangle
      bounds={squareBounds(pos, radius)}
      interactive={false}
      pathOptions={{
        color: SCAN_COLOR,
        weight: 1.5,
        dashArray: "4 6",
        opacity: 0.6,
        fillColor: SCAN_COLOR,
        fillOpacity: 0.04,
      }}
    />
  );
}

/**
 * Invisible map event listener that reports background clicks to the parent.
 *
 * Used to reposition the scan center without selecting a polygon feature.
 *
 * @param props.onClick - Called with `(lat, lng)` on map click.
 * @returns null (no DOM output).
 */
function MapClick({ onClick }: { onClick: (lat: number, lng: number) => void }) {
  useMapEvents({
    click(e: LeafletMouseEvent) {
      // Alt+drag is circle-lasso selection — don't reposition the scan square.
      if (e.originalEvent.altKey) return;
      onClick(e.latlng.lat, e.latlng.lng);
    },
  });
  return null;
}

/**
 * Alt+drag a dashed circle; on mouseup select intersecting footprints for merge.
 * Escape or near-zero radius cancels. Shift+mouseup adds to the existing selection.
 * Uses DOM listeners on the map container so drags can start over polygons too.
 */
function CircleLasso({
  features,
  enabled = false,
  onLassoSelect,
}: {
  features: Feature[];
  enabled?: boolean;
  onLassoSelect: (ids: number[], mode: "replace" | "add") => void;
}) {
  const map = useMap();
  const [draft, setDraft] = useState<{ center: LatLng; radiusM: number } | null>(null);
  const startRef = useRef<LatLng | null>(null);
  const activeRef = useRef(false);
  const shiftRef = useRef(false);
  const featuresRef = useRef(features);
  featuresRef.current = features;
  const onSelectRef = useRef(onLassoSelect);
  onSelectRef.current = onLassoSelect;

  useEffect(() => {
    const el = map.getContainer();

    const finish = (ev: MouseEvent) => {
      if (!activeRef.current) return;
      const start = startRef.current;
      const end = map.mouseEventToLatLng(ev);
      const radiusM = start ? map.distance(start, end) : 0;
      const add = shiftRef.current || ev.shiftKey;
      activeRef.current = false;
      startRef.current = null;
      map.dragging.enable();
      setDraft(null);
      if (!start || radiusM < 5) return;
      const ids = idsIntersectingCircle(
        featuresRef.current,
        start.lat,
        start.lng,
        radiusM
      );
      onSelectRef.current(ids, add ? "add" : "replace");
    };

    const onDown = (ev: MouseEvent) => {
      if ((!enabled && !ev.altKey) || ev.button !== 0) return;
      ev.preventDefault();
      ev.stopPropagation();
      map.dragging.disable();
      activeRef.current = true;
      shiftRef.current = ev.shiftKey;
      const start = map.mouseEventToLatLng(ev);
      startRef.current = start;
      setDraft({ center: start, radiusM: 0 });
    };

    const onMove = (ev: MouseEvent) => {
      if (!activeRef.current || !startRef.current) return;
      shiftRef.current = ev.shiftKey;
      const cur = map.mouseEventToLatLng(ev);
      setDraft({ center: startRef.current, radiusM: map.distance(startRef.current, cur) });
    };

    const onUp = (ev: MouseEvent) => finish(ev);

    const onKey = (ev: KeyboardEvent) => {
      if (ev.key !== "Escape" || !activeRef.current) return;
      activeRef.current = false;
      startRef.current = null;
      setDraft(null);
      map.dragging.enable();
    };

    el.addEventListener("mousedown", onDown, true);
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    window.addEventListener("keydown", onKey);
    return () => {
      el.removeEventListener("mousedown", onDown, true);
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      window.removeEventListener("keydown", onKey);
      map.dragging.enable();
    };
  }, [map, enabled]);

  if (!draft || draft.radiusM <= 0) return null;
  return (
    <Circle
      center={draft.center}
      radius={draft.radiusM}
      pathOptions={{
        color: "#ffffff",
        weight: 2,
        dashArray: "6 6",
        fillColor: "#38bdf8",
        fillOpacity: 0.12,
        interactive: false,
      }}
    />
  );
}

/**
 * Keep Leaflet sized to its container after sidebar open/close (or any layout change).
 * Without this, collapsing the tools panel leaves a blank gray/white strip where tiles
 * were never redrawn.
 */
function InvalidateMapSize({ layoutKey }: { layoutKey: boolean | number }) {
  const map = useMap();
  useEffect(() => {
    const host = map.getContainer().parentElement ?? map.getContainer();
    let raf = 0;
    let lastW = 0;
    let lastH = 0;
    const run = () => map.invalidateSize({ animate: false });
    const schedule = () => {
      if (raf) window.cancelAnimationFrame(raf);
      raf = window.requestAnimationFrame(run);
    };
    run();
  // Match the shortened sidebar width transition in map-shell.css.
    const t1 = window.setTimeout(run, 32);
    const t2 = window.setTimeout(run, 120);
    const t3 = window.setTimeout(run, 180);
    let ro: ResizeObserver | undefined;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver((entries) => {
        const rect = entries[0]?.contentRect;
        if (!rect) return;
        if (Math.abs(rect.width - lastW) < 1 && Math.abs(rect.height - lastH) < 1) {
          return;
        }
        lastW = rect.width;
        lastH = rect.height;
        schedule();
      });
      ro.observe(host);
    }
    return () => {
      if (raf) window.cancelAnimationFrame(raf);
      window.clearTimeout(t1);
      window.clearTimeout(t2);
      window.clearTimeout(t3);
      ro?.disconnect();
    };
  }, [map, layoutKey]);
  return null;
}

/** Props for the main FootprintMap component (all state owned by parent App). */
function CursorReporter({onPosition}:{onPosition:(position:[number,number])=>void}) {
  const last=useRef(0);
  useMapEvents({mousemove(event){if(Date.now()-last.current<80)return;last.current=Date.now();onPosition([event.latlng.lat,event.latlng.lng]);}});
  return null;
}

interface Props {
  splitPoints?: [number, number][];
  cityBoundary?: Feature<LineString> | null;
  cityGrid?: CityGrid | null;
  independentFeatureNavigation?: boolean;
  onCursorPosition?: (position:[number,number])=>void;
  /** Initial map center `[lat, lng]` — the current area's, not a fixed default. */
  center?: [number, number];
  /** Initial zoom level for `center`. */
  zoom?: number;
  /** Toggle Phase-3 candidate polygons. */
  showCandidates: boolean;
  /** Toggle unscanned / remaining coverage overlay. */
  showCoverageRemaining?: boolean;
  /** Toggle MS footprints that lack a confirmed overlap. */
  showMsMiss?: boolean;
  /** Toggle completed 500 m grid cells. */
  showGridDone?: boolean;
  /** Toggle amber overlay of land cells with ≥1 confirmed buildings (scan targets). */
  showGridWithBuildings?: boolean;
  /** Toggle latest live-scan detection results. */
  showScan: boolean;
  /** Hand-painted roofs awaiting approval (separate from CV scan queue). */
  showPaintApproval?: boolean;
  /** Pinpoints that have not been segmented yet. */
  paintLaterPoints?: { id: number; lat: number; lng: number; status: string }[];
  /** Toggle persisted confirmed building layer. */
  showConfirmed: boolean;
  candidates: FeatureCollection | null;
  /** City area not yet covered by scans. */
  coverageRemaining?: FeatureCollection | null;
  /** MS footprints with no confirmed detection overlap. */
  msMiss?: FeatureCollection | null;
  /** Toggle Grid Review Mode land-section overlay. */
  showGridReview?: boolean;
  /** Land-grid FeatureCollection with status pending|complete. */
  gridReviewSections?: FeatureCollection | null;
  /** Bump when section statuses change so GeoJSON restyles (avoid O(n) key filters). */
  gridReviewStyleKey?: number | string;
  /** The selected Grid Review cell; it is drawn border-only for unobstructed inspection. */
  gridActiveCellId?: string | null;
  /** Click a land section to select it for Mark Complete. */
  onSelectGridSection?: (props: Record<string, unknown>) => void;
  /** Completed land grid cells from batch_grid_scan progress. */
  gridDone?: FeatureCollection | null;
  /** Land cells that already have confirmed buildings (scan targets). */
  gridWithBuildings?: FeatureCollection | null;
  scanResults: FeatureCollection | null;
  confirmed: FeatureCollection | null;
  scanCenter: [number, number];
  scanRadius: number;
  /** Extra squares placed in Multiple scans mode (single mode uses scanCenter only). */
  plannedCircles?: { id: number; center: [number, number]; radius: number }[];
  /** Square currently being scanned in multi mode. */
  activeScanCircle?: { id: number; center: [number, number]; radius: number } | null;
  /** When true, only plannedCircles are drawn (multi mode). */
  hidePlacementCircle?: boolean;
  /** When set, a ghost square of this radius follows the pointer (placement preview). */
  hoverRadius?: number | null;
  /** GPS point dropped in GPS mode. */
  pickPoint?: [number, number] | null;
  /** Points placed in Multiple point mode. */
  multiPoints?: { id: number; center: [number, number] }[];
  /** Click location while painting (shown as a small white marker). */
  paintClick?: [number, number] | null;
  /** Preview polygon from Paint mode (not yet saved). */
  paintPreview?: Feature | null;
  /** Bump to force the candidate GeoJSON layer to remount and restyle. */
  candidatesVersion: number;
  /** Bump to force scan results layer remount after new scan. */
  scanVersion: number;
  /** Bump to force confirmed layer remount after DB updates. */
  confirmedVersion: number;
  /** Selected candidate id (string) for highlight outline. */
  selectedId: string | null;
  /** Detection ids selected for merge (shift-click). */
  mergeSelectedIds: number[];
  /** Detection id under keyboard review (white focus outline). */
  focusedDetectionId: number | null;
  flyTarget: [number, number] | null;
  flyVersion: number;
  /** Optional section bounds for Grid Review (takes precedence over flyTarget when set). */
  fitBoundsTarget?: [[number, number], [number, number]] | null;
  fitBoundsVersion?: number;
  onSelectCandidate: (props: Record<string, unknown>) => void;
  onSelectDetection: (props: Record<string, unknown>, opts?: { shiftKey?: boolean }) => void;
  onSelectConfirmed: (props: Record<string, unknown>, opts?: { shiftKey?: boolean }) => void;
  onScanCenter: (lat: number, lng: number) => void;
  /**
   * Alt+drag circle lasso finished — ids intersecting the circle.
   * mode=replace clears prior merge selection; mode=add unions with it (Shift held).
   */
  onLassoSelect?: (ids: number[], mode: "replace" | "add") => void;
  /** When true, drag draws a circle lasso without holding Alt. */
  circleSelectEnabled?: boolean;
  /** Select the containing grid cell even when a footprint receives the click. */
  gridSelectEnabled?: boolean;
  /** Bumps when sidebar opens/closes so the map reflows to full width. */
  layoutKey?: boolean | number;
  /**
   * This session's verdicts, keyed by detection id. The scan layer keeps a
   * stable feature set and styles from this map, so accepting or rejecting is a
   * restyle rather than a rebuild. Rejected ids are drawn invisible.
   */
  detectionStatusById?: Record<number, "confirmed" | "rejected">;
  /** Debounced viewport reports so App can scope large layers to what is on screen. */
  onViewportChange?: (
    bbox: [number, number, number, number],
    zoom: number
  ) => void;
}

/**
 * Report the visible bbox once the map exists, then again after pan/zoom settles.
 *
 * Why: the confirmed layer grows without bound as the city fills in. Above a
 * threshold App refetches it for the viewport only, which needs the map to say
 * where the user is looking before the first download — not only after a pan.
 * Later moves are debounced so a drag reports once, not per frame.
 */
function ViewportWatcher({
  onViewportChange,
}: {
  onViewportChange: (bbox: [number, number, number, number], zoom: number) => void;
}) {
  const cbRef = useRef(onViewportChange);
  cbRef.current = onViewportChange;
  const timerRef = useRef<number | null>(null);
  const map = useMapEvents({
    moveend: () => schedule(),
    zoomend: () => schedule(),
  });

  function report() {
    const b = map.getBounds();
    cbRef.current(
      [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()],
      map.getZoom()
    );
  }

  function schedule() {
    if (timerRef.current != null) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      report();
    }, 400);
  }

  useEffect(() => {
    report();
    return () => {
      if (timerRef.current != null) window.clearTimeout(timerRef.current);
    };
    // The Leaflet map instance is stable for the life of this watcher.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [map]);
  return null;
}

/** Stable default so the style memo below is not invalidated every render. */
const EMPTY_STATUS: Record<number, "confirmed" | "rejected"> = {};

/** Rejected detections stay in the layer but are drawn away entirely. */
const HIDDEN_STYLE: PathOptions = {
  opacity: 0,
  fillOpacity: 0,
  weight: 0,
};

/**
 * Main map component: satellite basemap plus review/scan GeoJSON overlays.
 *
 * @param props - Layer visibility, GeoJSON data, scan placement, and event callbacks.
 * @returns Full-height Leaflet MapContainer tree.
 */
function FootprintMap({
  showCandidates,
  showCoverageRemaining = false,
  showMsMiss = false,
  showGridDone = false,
  showGridWithBuildings = false,
  showGridReview = false,
  showScan,
  showPaintApproval = false,
  paintLaterPoints = [],
  showConfirmed,
  candidates,
  coverageRemaining = null,
  msMiss = null,
  gridDone = null,
  splitPoints = [],
  cityBoundary = null,
  cityGrid = null,
  gridWithBuildings = null,
  gridReviewSections = null,
  gridReviewStyleKey = 0,
  gridActiveCellId = null,
  onSelectGridSection,
  scanResults,
  confirmed,
  scanCenter,
  scanRadius,
  plannedCircles = [],
  activeScanCircle = null,
  hidePlacementCircle = false,
  hoverRadius = null,
  pickPoint = null,
  multiPoints = [],
  paintClick = null,
  paintPreview = null,
  candidatesVersion,
  scanVersion,
  confirmedVersion,
  selectedId,
  mergeSelectedIds,
  focusedDetectionId,
  flyTarget,
  flyVersion,
  fitBoundsTarget = null,
  fitBoundsVersion = 0,
  onSelectCandidate,
  onSelectDetection,
  onSelectConfirmed,
  onScanCenter,
  onLassoSelect,
  circleSelectEnabled = false,
  gridSelectEnabled = false,
  layoutKey = true,
  detectionStatusById = EMPTY_STATUS,
  onViewportChange,
  onCursorPosition,
  independentFeatureNavigation = false,
  center = MAP_CENTER,
  zoom = MAP_ZOOM,
}: Props) {
  /** Style function for candidate polygons by review status and selection. */
  const candidateStyle = (feature?: Feature<Geometry>): PathOptions => {
    const props = (feature?.properties ?? {}) as Record<string, unknown>;
    const status = (props.status as string) ?? "pending";
    const color = STATUS_COLORS[status] ?? STATUS_COLORS.pending;
    const selected = props.id === selectedId;
    return {
      color: selected ? "#ffffff" : color,
      weight: selected ? 3 : 2,
      fillColor: color,
      fillOpacity: 0.4,
    };
  };

  /** Attach click handler to each candidate feature (stops map scan-center click). */
  const onEachCandidate = (feature: Feature<Geometry>, layer: Layer) => {
    layer.on("click", (e) => {
      e.originalEvent?.stopPropagation(); // don't also move the scan circle
      onSelectCandidate((feature.properties ?? {}) as Record<string, unknown>);
    });
  };

  const mergeIdSet = useMemo(() => new Set(mergeSelectedIds), [mergeSelectedIds]);

  /** Style live-scan detections: coral pending, green confirmed; focus/merge highlights. */
  const scanStyle = (feature?: Feature<Geometry>): PathOptions => {
    const props = (feature?.properties ?? {}) as Record<string, unknown>;
    const detId = Number(props.id);
    const focused = Number(props.id) === focusedDetectionId;
    const mergePick = mergeIdSet.has(detId);
    // Verdict wins over the property baked into the feature at load time: the
    // layer is not rebuilt per decision, so the property is a stale snapshot.
    const status = String(detectionStatusById[detId] ?? props.status ?? "pending");
    if (status === "rejected") return HIDDEN_STYLE;
    const color = status === "confirmed" ? CONFIRMED_COLOR : SCAN_COLOR;
    return {
      color: mergePick ? "#ffffff" : focused ? FOCUS_COLOR : color,
      weight: mergePick || focused ? 3 : 1.5,
      dashArray: mergePick ? "6 4" : undefined,
      fillColor: color,
      // Merge/lasso selection: outline only so satellite imagery stays visible.
      fillOpacity: mergePick ? 0 : focused ? 0.35 : 0.25,
    };
  };

  /** Style persisted confirmed layer; merge selection uses dashed white outline. */
  const confirmedStyle = (feature?: Feature<Geometry>): PathOptions => {
    const props = (feature?.properties ?? {}) as Record<string, unknown>;
    const detId = Number(props.id);
    const mergePick = mergeIdSet.has(detId);
    return {
      color: mergePick ? "#ffffff" : CONFIRMED_COLOR,
      weight: mergePick ? 3 : 1.5,
      dashArray: mergePick ? "6 4" : undefined,
      fillColor: CONFIRMED_COLOR,
      fillOpacity: mergePick ? 0 : 0.3,
    };
  };

  /** Click on a live-scan detection polygon (supports shift-merge). */
  const onDetectionClick = (feature: Feature<Geometry>, e: LeafletMouseEvent) => {
    if (e.originalEvent?.altKey) return;
    const props = (feature.properties ?? {}) as Record<string, unknown>;
    // Rejected footprints are invisible but still in the layer; ignore their hits.
    if (detectionStatusById[Number(props.id)] === "rejected") return;
    // Leaflet's Canvas renderer dispatches to the map after the path handler;
    // stopping only the native event does not stop that second dispatch.
    DomEvent.stopPropagation(e);
    if (gridSelectEnabled) {
      onScanCenter(e.latlng.lat, e.latlng.lng);
      return;
    }
    onSelectDetection(props, { shiftKey: Boolean(e.originalEvent?.shiftKey) });
  };

  /** Click on a confirmed building polygon (supports shift-merge). */
  const onConfirmedClick = (feature: Feature<Geometry>, e: LeafletMouseEvent) => {
    if (e.originalEvent?.altKey) return;
    DomEvent.stopPropagation(e);
    if (gridSelectEnabled) {
      onScanCenter(e.latlng.lat, e.latlng.lng);
      return;
    }
    onSelectConfirmed((feature.properties ?? {}) as Record<string, unknown>, {
      shiftKey: Boolean(e.originalEvent?.shiftKey),
    });
  };

  const onGridSectionClick = (feature: Feature<Geometry>, e: LeafletMouseEvent) => {
    e.originalEvent?.stopPropagation();
    onSelectGridSection?.((feature.properties ?? {}) as Record<string, unknown>);
  };

  /** Grid status by cell id — same staleness reason as `detectionStatusById`. */
  const gridStatusById = useMemo(() => {
    const map: Record<string, string> = {};
    for (const f of gridReviewSections?.features ?? []) {
      const props = (f.properties ?? {}) as Record<string, unknown>;
      map[String(props.id ?? "")] = gridReviewState(props);
    }
    return map;
  }, [gridReviewSections]);

  /** Community mark by cell id. The Leaflet feature object can be stale; the id is not. */
  const communityById = useMemo(() => {
    const map: Record<string, string> = {};
    for (const f of gridReviewSections?.features ?? []) {
      const props = (f.properties ?? {}) as Record<string, unknown>;
      const mark = props.community_status;
      if (mark === "flagged" || mark === "reviewed") map[String(props.id ?? "")] = mark;
    }
    return map;
  }, [gridReviewSections]);

  const gridSectionStyle = (feature?: Feature<Geometry>): PathOptions => {
    const props = (feature?.properties ?? {}) as Record<string, unknown>;
    const cellId = String(props.id ?? "");
    const status = gridStatusById[cellId] ?? String(props.status ?? "pending");
    const mark = communityById[cellId];
    const community = mark === "flagged" || mark === "reviewed" ? mark : null;
    const reviewState =
      status === "ai_reviewed" || status === "complete" ? status : "pending";
    // Leaflet's setStyle merges, so every branch sets fill and dashArray.
    // Community review replaces purple or green so the cell turns yellow where
    // the reviewer is standing. A selected cell with no community mark stays
    // clear unless it is already done.
    const selected = cellId === gridActiveCellId;
    return gridCellPaint(reviewState, community, selected, gridSelectEnabled && selected);
  };

  // Style keys: restyle only focus + changed verdicts + merge picks (not every polygon).
  const prevFocusRef = useRef<number | null | undefined>(focusedDetectionId);
  const prevStatusRef = useRef(detectionStatusById);
  const prevMergeIdsRef = useRef<number[]>(mergeSelectedIds);
  const mergeKey = mergeSelectedIds.join(",");

  const { scanStyleKey, scanStyleTouchIds, confirmedStyleTouchIds } = useMemo(() => {
    const mergeChanged = mergeKey !== prevMergeIdsRef.current.join(",");
    const touchIds = computeScanStyleTouchIds({
      focusedDetectionId,
      prevFocusId: prevFocusRef.current,
      detectionStatusById,
      prevStatusById: prevStatusRef.current,
      mergeSelectedIds,
      prevMergeSelectedIds: prevMergeIdsRef.current,
      mergeChanged,
    });
    const touchSig = touchIds ? touchIds.slice().sort((a, b) => a - b).join(",") : "all";
    return {
      scanStyleKey: `${focusedDetectionId ?? "-"}|${mergeKey}|${touchSig}`,
      scanStyleTouchIds: touchIds,
      // Confirmed layer only cares about merge outline changes.
      confirmedStyleTouchIds: mergeChanged
        ? [...new Set([...mergeSelectedIds, ...prevMergeIdsRef.current])]
        : null,
    };
  }, [focusedDetectionId, detectionStatusById, mergeSelectedIds, mergeKey]);

  useEffect(() => {
    prevFocusRef.current = focusedDetectionId;
    prevStatusRef.current = detectionStatusById;
    prevMergeIdsRef.current = mergeSelectedIds;
  }, [focusedDetectionId, detectionStatusById, mergeSelectedIds]);

  const lassoFeatures = useMemo(() => {
    return [
      ...((showScan && scanResults?.features) || []).filter((f) => {
        if (
          detectionStatusById[Number((f.properties as Record<string, unknown>)?.id)] ===
          "rejected"
        ) {
          return false;
        }
        const paint = (f.properties as { model?: string } | null)?.model === "paint";
        return showPaintApproval ? !paint : true;
      }),
      ...((showPaintApproval && scanResults?.features) || []).filter(
        (f) => (f.properties as { model?: string } | null)?.model === "paint"
      ),
      ...((showConfirmed && confirmed?.features) || []),
    ];
  }, [showScan, showPaintApproval, scanResults, detectionStatusById, showConfirmed, confirmed]);

  return (
    <MapContainer
      center={center}
      zoom={zoom}
      maxZoom={MAP_MAX_ZOOM}
      zoomControl={false}
      attributionControl={false}
      // Rapid selection clicks must not trigger Leaflet's double-click zoom.
      doubleClickZoom={false}
      // Draw vectors into a canvas instead of one SVG <path> per polygon. The
      // city now holds >10k confirmed footprints, and as SVG that is >10k DOM
      // nodes the browser must lay out and repaint on every pan, zoom and hover
      // — which is what made the map crawl. Canvas repaints them as one bitmap.
      preferCanvas
      style={{ height: "100%", width: "100%" }}
    >
      <MapClick onClick={onScanCenter} />
      <AttributionControl position="bottomleft" prefix={false} />
      <ZoomControl position="bottomright" />
      {onCursorPosition && <CursorReporter onPosition={onCursorPosition}/>}
      {onLassoSelect && (
        <CircleLasso
          features={lassoFeatures}
          enabled={circleSelectEnabled}
          onLassoSelect={onLassoSelect}
        />
      )}
      <FlyTo target={fitBoundsTarget && !independentFeatureNavigation ? null : flyTarget} version={flyVersion} />
      <FitBounds target={fitBoundsTarget} version={fitBoundsVersion} />
      <InvalidateMapSize layoutKey={layoutKey} />
      {onViewportChange && <ViewportWatcher onViewportChange={onViewportChange} />}
      {hoverRadius != null && <HoverSquare radius={hoverRadius} />}
      <TileLayer
        url={SATELLITE_TILES}
        attribution={SATELLITE_ATTRIBUTION}
        maxZoom={MAP_MAX_ZOOM}
        maxNativeZoom={MAP_MAX_NATIVE_ZOOM}
      />
      <MapScale />

      {!hidePlacementCircle && (
        <Rectangle
          bounds={squareBounds(scanCenter, scanRadius)}
          pathOptions={{ color: SCAN_COLOR, weight: 2, dashArray: "6 6", fillOpacity: 0.05 }}
        />
      )}
      {plannedCircles.map((c) => (
        <Rectangle
          key={c.id}
          bounds={squareBounds(c.center, c.radius)}
          pathOptions={{ color: SCAN_COLOR, weight: 2, dashArray: "4 4", fillOpacity: 0.08 }}
        />
      ))}
      {activeScanCircle && (
        <Rectangle
          key={`active-${activeScanCircle.id}`}
          bounds={squareBounds(activeScanCircle.center, activeScanCircle.radius)}
          pathOptions={{ color: "#facc15", weight: 3, dashArray: "2 4", fillOpacity: 0.12 }}
        />
      )}
      {pickPoint && (
        <CircleMarker
          center={pickPoint}
          radius={5}
          pathOptions={{
            color: "#0f172a",
            weight: 1.5,
            fillColor: "#ffffff",
            fillOpacity: 0.95,
          }}
        />
      )}
      {multiPoints.map((p) => (
        <CircleMarker
          key={`mp-${p.id}`}
          center={p.center}
          radius={5}
          pathOptions={{
            color: "#0f172a",
            weight: 1.5,
            fillColor: "#ffffff",
            fillOpacity: 0.95,
          }}
        />
      ))}

      {showCoverageRemaining && coverageRemaining && coverageRemaining.features.length > 0 && (
        <GeoJSON
          key={`coverage-remaining-${coverageRemaining.features.length}`}
          data={coverageRemaining}
          style={{
            color: "#38bdf8",
            weight: 1,
            fillColor: "#0ea5e9",
            fillOpacity: 0.18,
            dashArray: "4 4",
          }}
        />
      )}

      {showMsMiss && msMiss && msMiss.features.length > 0 && (
        <GeoJSON
          key={`ms-miss-${msMiss.features.length}`}
          data={msMiss}
          style={{
            color: "#fb7185",
            weight: 1.5,
            fillColor: "#fb7185",
            fillOpacity: 0.35,
          }}
        />
      )}

      {splitPoints.map((point, i) => <CircleMarker key={i} center={point} radius={4} interactive={false} />)}
      {splitPoints.length === 2 && <Polyline positions={splitPoints} interactive={false} pathOptions={{ color: "#ff6b4a", weight: 3 }} />}
      {cityGrid && cityGrid.features.length > 0 && (
        <Pane name="city-scan-grid" style={{ zIndex: 390, pointerEvents: "none" }}>
          <GeoJSON
            key={`${cityGrid.progress.size_m}:${cityGrid.progress.revision}`}
            data={cityGrid}
            interactive={false}
            filter={(cell) => cell.properties?.status !== "unscanned"}
            style={(cell) => {
              const status = cell?.properties?.status;
              switch (status) {
                case "running": return { stroke: false, fillColor: "#86efac", fillOpacity: 0.62 };
                case "failed": return { stroke: false, fillColor: "#f87171", fillOpacity: 0.28 };
                case "scanned":
                case "rescanned": return { stroke: false, fillColor: "#16a34a", fillOpacity: 0.45 };
                default: return { stroke: false, fill: false };
              }
            }}
          />
          <GeoJSON
            key={`lines-${cityGrid.progress.size_m}:${cityGrid.progress.total}`}
            data={cityGrid.lines}
            interactive={false}
            style={{ color: "#c4b5fd", weight: 1, opacity: 0.65 }}
          />
        </Pane>
      )}
      {cityBoundary && <GeoJSON data={cityBoundary} interactive={false} style={{ color: "#ffffff", weight: 2 }} />}
      {showGridDone && gridDone && gridDone.features.length > 0 && (
        <GeoJSON
          key={`grid-done-${gridDone.features.length}`}
          data={gridDone}
          style={{
            color: "#c4b5fd",
            weight: 1.5,
            fillColor: "#a78bfa",
            fillOpacity: 0.22,
          }}
        />
      )}

      {showGridWithBuildings &&
        gridWithBuildings &&
        gridWithBuildings.features.length > 0 && (
          <Pane name="grid-with-buildings" style={{ zIndex: 615 }}>
            <GeoJSON
              key={`grid-with-buildings-${gridWithBuildings.features.length}`}
              data={gridWithBuildings}
              style={{
                color: "#ef4444",
                weight: 2,
                fillColor: "#f87171",
                fillOpacity: 0.14,
              }}
            />
          </Pane>
        )}

      {showGridReview && gridReviewSections && gridReviewSections.features.length > 0 && (
        <StyledGeoJSON
          data={gridReviewSections}
          dataKey={gridReviewSections.features.length}
          styleKey={gridReviewStyleKey}
          style={gridSectionStyle}
          onFeatureClick={onGridSectionClick}
          pane="grid-review"
          paneZIndex={620}
        />
      )}
      {showGridReview && fitBoundsTarget && (
        <Pane name="grid-review-active" style={{ zIndex: 625 }}>
          {/* The active cell is a guide, not a mask: its centre stays transparent
              so reviewers can inspect satellite imagery and building footprints. */}
          <Rectangle
            bounds={fitBoundsTarget}
            pathOptions={{
              color:
                gridActiveCellId && communityById[gridActiveCellId] === "reviewed"
                  ? "#38bdf8"
                  : gridActiveCellId && communityById[gridActiveCellId] === "flagged"
                    ? "#f59e0b"
                    : gridActiveCellId && gridStatusById[gridActiveCellId] === "ai_reviewed"
                      ? "#c084fc"
                      : "#86efac",
              weight: 2.5,
              fill: false,
              interactive: false,
            }}
          />
        </Pane>
      )}

      {/* Both building layers share one Canvas renderer. Separate canvases
          cover the entire map, so the upper one steals clicks meant for
          footprints drawn on the lower one, even outside its own polygons. */}
      {showConfirmed && confirmed && (
        <StyledGeoJSON
          data={confirmed}
          dataKey={confirmedVersion}
          styleKey={mergeKey}
          styleTouchIds={confirmedStyleTouchIds}
          style={confirmedStyle}
          onFeatureClick={onConfirmedClick}
          pane="review-buildings"
          paneZIndex={645}
        />
      )}

      {/* Candidates sit under live-scan so review clicks aren't stolen by the
          (often large) candidate polygon layer. */}
      {showCandidates && candidates && (
        <GeoJSON
          key={`candidates-${candidatesVersion}`}
          data={candidates}
          style={candidateStyle}
          onEachFeature={onEachCandidate}
        />
      )}

      {showScan && scanResults && (
        <StyledGeoJSON
          data={{
            type: "FeatureCollection",
            features: scanResults.features.filter((feature) => {
              const paint = (feature.properties as { model?: string } | null)?.model === "paint";
              return showPaintApproval ? !paint : true;
            }),
          }}
          dataKey={`${scanVersion}:${showPaintApproval ? "split" : "all"}`}
          styleKey={scanStyleKey}
          styleTouchIds={scanStyleTouchIds}
          style={scanStyle}
          onFeatureClick={onDetectionClick}
          pane="review-buildings"
          paneZIndex={645}
        />
      )}
      {showPaintApproval && scanResults && (
        <StyledGeoJSON
          data={{
            type: "FeatureCollection",
            features: scanResults.features.filter(
              (feature) => (feature.properties as { model?: string } | null)?.model === "paint"
            ),
          }}
          dataKey={`${scanVersion}-paint-approval`}
          styleKey={scanStyleKey}
          style={() => ({
            color: "#b45309",
            weight: 2,
            fillColor: "#fbbf24",
            fillOpacity: 0.35,
          })}
          onFeatureClick={onDetectionClick}
          pane="review-buildings"
          paneZIndex={645}
        />
      )}

      {/* Paint preview must sit above MS footprints / households or it looks "missing". */}
      {/* Preview canvases cover the whole map even after their last path is
          removed. Keep this visual-only pane from intercepting building clicks. */}
      <Pane name="paint-preview" style={{ zIndex: 650, pointerEvents: "none" }}>
        {paintLaterPoints.filter((point) => point.status !== "done").map((point) => (
          <CircleMarker
            key={`paint-later-${point.id}`}
            center={[point.lat, point.lng]}
            radius={6}
            interactive={false}
            pathOptions={{
              color: "#0f172a",
              weight: 1.5,
              fillColor: "#fbbf24",
              fillOpacity: 0.95,
            }}
          />
        ))}
        {paintClick && (
          <CircleMarker
            center={paintClick}
            radius={4}
            interactive={false}
            pathOptions={{
              color: "#0f172a",
              weight: 1.5,
              fillColor: "#ffffff",
              fillOpacity: 1,
            }}
          />
        )}
        {paintPreview?.geometry && (
          <GeoJSON
            key={`paint-preview-${String((paintPreview.properties as Record<string, unknown>)?.lat)}-${String((paintPreview.properties as Record<string, unknown>)?.lng)}-${String((paintPreview.properties as Record<string, unknown>)?.area_m2)}`}
            data={
              {
                type: "FeatureCollection",
                features: [paintPreview],
              } as FeatureCollection
            }
            interactive={false}
            style={() => ({
              color: "#ffffff",
              weight: 3,
              dashArray: "6 4",
              fillColor: PAINT_COLOR,
              fillOpacity: 0.55,
            })}
          />
        )}
      </Pane>
    </MapContainer>
  );
}

export default memo(FootprintMap);
