import GridCellPicker from "./GridCellPicker";
/** Choose a scan or paint tool and set its map extent. */

import { useState, type Dispatch, type SetStateAction } from "react";
import type { Feature } from "geojson";
import {
  SCAN_COLOR,
  SCAN_RADIUS_MAX,
  SCAN_RADIUS_MIN,
} from "../../config";
import { humanizeApiError } from "../../lib/apiClient";
import type { PaintLaterPoint } from "../../lib/paintLaterApi";
import type { MapTool, PlannedCircle, PlannedPoint } from "../../types";
import ConfirmDialog from "../ConfirmDialog";
import Icon from "../Icon";

const TOOLS: readonly (readonly [MapTool, string])[] = [
  ["single", "Square"],
  ["multi", "Multi"],
  ["paint", "Paint now"],
  ["paintlater", "Paint later"],
  ["click", "Point"],
  ["multipoint", "Points"],
  ["select", "Select"],
  ["point", "GPS"],
  ["circle", "Circle"],
] as const;

export interface ScanToolsPanelProps {
  queueLength: number;
  mapTool: MapTool;
  multiMode: boolean;
  scanning: boolean;
  painting: boolean;
  merging: boolean;
  selectTool: (id: MapTool) => void;
  pickPoint: [number, number] | null;
  clearPickPoint: () => void;
  copyPickPoint: () => void;
  copiedMsg: string | null;
  eraseOnClick: boolean;
  setEraseOnClick: Dispatch<SetStateAction<boolean>>;
  multiPoints: PlannedPoint[];
  setMultiPoints: Dispatch<SetStateAction<PlannedPoint[]>>;
  runMultiPoints: () => void;
  paintLaterPoints: PaintLaterPoint[];
  removePaintLaterPin: (id: number) => void;
  runPaintLater: () => void;
  clearPaintState: () => void;
  paintMsg: string | null;
  paintPreview: Feature | null;
  savePaintPreview: () => void;
  scanRadius: number;
  setScanRadius: (n: number) => void;
  scanCenter: [number, number];
  plannedCircles: PlannedCircle[];
  setPlannedCircles: Dispatch<SetStateAction<PlannedCircle[]>>;
  handleScan: () => void;
  handleEraseCircle: () => void;
  handleMapUndo: () => void;
  canUndoMapAction: boolean;
  scanMsg: string | null;
  scanCount: number;
  downloadScanGeoJSON: () => void;
  gridReviewEnabled: boolean;
  gridReviewLoading: boolean;
  gridActionError: string | null;
  gridActiveId: string | null;
  gridBusy: boolean;
  gridSectionStatus: (cellId: string | null) => "pending" | "ai_reviewed" | "complete" | null;
  onOpenGridActions: () => void;
  onFocusGridSection: (cellId: string) => boolean;
  onUndoGridSectionComplete: () => void;
  gridScanning: boolean;
  onScanGrid: () => void;
}

export default function ScanToolsPanel({
  queueLength,
  mapTool,
  multiMode,
  scanning,
  painting,
  merging,
  selectTool,
  pickPoint,
  clearPickPoint,
  copyPickPoint,
  copiedMsg,
  eraseOnClick,
  setEraseOnClick,
  multiPoints,
  setMultiPoints,
  runMultiPoints,
  paintLaterPoints,
  removePaintLaterPin,
  runPaintLater,
  clearPaintState,
  paintMsg,
  paintPreview,
  savePaintPreview,
  scanRadius,
  setScanRadius,
  scanCenter,
  plannedCircles,
  setPlannedCircles,
  handleScan,
  handleEraseCircle,
  handleMapUndo,
  canUndoMapAction,
  scanMsg,
  scanCount,
  downloadScanGeoJSON,
  gridReviewEnabled,
  gridReviewLoading,
  gridActionError,
  gridActiveId,
  gridBusy,
  gridSectionStatus,
  onOpenGridActions,
  onFocusGridSection,
  onUndoGridSectionComplete,
  gridScanning,
  onScanGrid,
}: ScanToolsPanelProps) {
  // Circle erase is batch-reversible via Undo next to Erase; still confirm first.
  const [confirmErase, setConfirmErase] = useState(false);
  const eraseTargets = multiMode ? plannedCircles.length : 1;
  const activeGridStatus = gridSectionStatus(gridActiveId);
  // Collapse any leftover libpq multi-IP dumps (also applied at the
  // API boundary — display-time is the last line of defense for stale state).
  const displayScanMsg = scanMsg ? humanizeApiError(scanMsg) : null;

  function onRailKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    const delta = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1
      : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1
      : 0;
    if (delta === 0) return;
    e.preventDefault();
    const i = TOOLS.findIndex(([id]) => id === mapTool);
    const next = TOOLS[(i + delta + TOOLS.length) % TOOLS.length][0];
    selectTool(next);
    document.getElementById(`tool-${next}`)?.focus();
  }

  return (
    <section className={`card accent${queueLength > 0 ? " card-compact" : ""}`}>
      <div className="card-title">
        <span className="dot" style={{ background: SCAN_COLOR }} />
        Tools
      </div>
      {/* A radio group, not tabs: exactly one tool is active and the controls
          below are that tool's settings rather than a swapped-in panel. Arrow
          keys move between tools so the whole rail costs one Tab stop. */}
      <div className="tool-rail" role="radiogroup" aria-label="Map tools" onKeyDown={onRailKeyDown}>
        {TOOLS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="radio"
            id={`tool-${id}`}
            aria-checked={mapTool === id}
            tabIndex={mapTool === id ? 0 : -1}
            className={`tool-rail-btn${mapTool === id ? " active" : ""}`}
            disabled={scanning || painting}
            onClick={() => selectTool(id)}
          >
            {label}
          </button>
        ))}
      </div>
      <button
        type="button"
        className="btn btn-scan"
        style={{ width: "100%", marginTop: 8 }}
        disabled={scanning || painting || merging || gridScanning}
        onClick={onScanGrid}
      >
        {gridScanning ? "Scanning grid…" : "Scan Grid"}
      </button>
      <p className="hint hint-callout">
        {mapTool === "point"
          ? "Click the map to drop a GPS point."
          : mapTool === "circle"
            ? "Drag a circle around bad footprints to select them, then Delete."
          : mapTool === "select"
            ? "Click a Grid Review cell to inspect or change its status. Mark it complete only after checking it."
          : mapTool === "click"
            ? "Click a building to select it. Shift+click to select multiple buildings."
          : mapTool === "multipoint"
            ? "Click roofs, then Run to save each as unconfirmed."
            : mapTool === "paint"
              ? "Click a missed roof to add it to Confirmed buildings."
              : multiMode
                ? "Place squares A, B, C… — scans run one at a time."
                : "Place a square, set size, then Scan or Erase."}
      </p>
      {mapTool === "click" ? null : mapTool === "circle" ? (
        <div className="hint" style={{ margin: "0 0 8px" }}>
          Drag from the circle center outward. Release to select every visible footprint
          the circle touches. Hold Shift while releasing to add to the current selection.
        </div>
      ) : mapTool === "select" ? (
        <>
          <div className="hint" style={{ margin: "0 0 8px" }}>
            Select a yellow, purple, or green cell to inspect or change its review status.
            Select one, inspect the imagery and buildings, then approve it as green
            below Edit footprints on the right.
          </div>
          <div className="coords mono">
            {gridReviewLoading
              ? "Loading grid…"
              : gridActiveId
                ? `${gridActiveId} · ${activeGridStatus === "ai_reviewed" ? "Automated review — awaiting your check" : activeGridStatus ?? "pending"}`
                : gridReviewEnabled
                  ? "No cell selected"
                  : "Grid Review off"}
          </div>
          {gridActionError && (
            <div className="hint" style={{ margin: "8px 0", color: "var(--danger)" }}>
              {gridActionError}
            </div>
          )}
          <GridCellPicker busy={gridBusy || gridReviewLoading} onFocus={onFocusGridSection} />
          <p className="hint">Yellow: pending · Purple: automated review · Green: human approved</p>
          <button type="button" className="btn btn-reset" onClick={onOpenGridActions}>Open section actions</button>
          <div className="btn-row">
            <button
              type="button"
              className="btn btn-reset"
              disabled={!gridActiveId || gridBusy || activeGridStatus === "pending"}
              onClick={() => void onUndoGridSectionComplete()}
            >
              Remove mark
            </button>
          </div>
        </>
      ) : mapTool === "point" ? (
        <>
          <div className="coords mono">
            {pickPoint
              ? `${pickPoint[0].toFixed(6)}, ${pickPoint[1].toFixed(6)}`
              : "No point yet"}
          </div>
          <div className="btn-row">
            <button
              type="button"
              className="btn btn-confirm"
              disabled={!pickPoint}
              onClick={() => void copyPickPoint()}
            >
              {copiedMsg === "Copied" ? "Copied ✓" : "Copy GPS"}
            </button>
            <button
              type="button"
              className="btn btn-reset"
              disabled={!pickPoint}
              onClick={() => clearPickPoint()}
            >
              Clear
            </button>
          </div>
          <div className="btn-row">
            <button
              type="button"
              className={`btn ${eraseOnClick ? "btn-erase" : "btn-reset"}`}
              disabled={merging}
              onClick={() => {
                setEraseOnClick((v) => {
                  if (!v) {
                    const ok = window.confirm(
                      "Enable erase-on-click? Clicking a footprint will reject it immediately."
                    );
                    if (!ok) return v;
                  }
                  return !v;
                });
              }}
            >
              {eraseOnClick ? "Erase on click: ON" : "Erase on click: OFF"}
            </button>
          </div>
          {eraseOnClick && (
            <div className="hint" style={{ margin: "8px 0 0" }}>
              Click a footprint to erase it.
            </div>
          )}
          {copiedMsg && copiedMsg !== "Copied" && (
            <div className="hint" style={{ margin: "8px 0 0" }}>{copiedMsg}</div>
          )}
        </>
      ) : mapTool === "multipoint" ? (
        <>
          {multiPoints.length > 0 && (
            <ul className="circle-list">
              {multiPoints.map((p, i) => (
                <li key={p.id}>
                  <span>
                    {String.fromCharCode(65 + (i % 26))} · {p.center[0].toFixed(5)},{" "}
                    {p.center[1].toFixed(5)}
                  </span>
                  <button
                    type="button"
                    className="mini-btn no"
                    disabled={painting}
                    title="Remove"
                    onClick={() => setMultiPoints((prev) => prev.filter((x) => x.id !== p.id))}
                  >
                    ✕
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div className="hint" style={{ margin: "0 0 8px" }}>
            {multiPoints.length === 0
              ? "No points yet."
              : `${multiPoints.length} ready`}
          </div>
          <div className="btn-row">
            <button
              type="button"
              className="btn btn-paint"
              disabled={multiPoints.length === 0 || painting}
              onClick={() => void runMultiPoints()}
            >
              {painting ? "Running…" : "Run"}
            </button>
            <button
              type="button"
              className="btn btn-reset"
              disabled={multiPoints.length === 0 || painting}
              onClick={() => {
                setMultiPoints([]);
                clearPaintState();
              }}
            >
              Clear
            </button>
          </div>
          {paintMsg && mapTool === "multipoint" && (
            <div className="hint" style={{ margin: "8px 0 0" }}>{paintMsg}</div>
          )}
        </>
      ) : mapTool === "paintlater" ? (
        <>
          {paintLaterPoints.filter((point) => point.status !== "done").length > 0 && (
            <ul className="circle-list">
              {paintLaterPoints.filter((point) => point.status !== "done").map((point, i) => (
                <li key={point.id}>
                  <span>
                    {String.fromCharCode(65 + (i % 26))} · {point.lat.toFixed(5)}, {point.lng.toFixed(5)}
                    {point.status === "failed" ? " · failed" : ""}
                  </span>
                  <button
                    type="button"
                    className="mini-btn no"
                    disabled={painting}
                    title="Remove"
                    onClick={() => removePaintLaterPin(point.id)}
                  >
                    ✕
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div className="hint" style={{ margin: "0 0 8px" }}>
            {paintLaterPoints.filter((point) => point.status !== "done").length === 0
              ? "Click a missing roof. Nothing is painted until you run the queue."
              : `${paintLaterPoints.filter((point) => point.status !== "done").length} pinned. You can still mark the cell green, yellow, or light blue.`}
          </div>
          <div className="btn-row">
            <button
              type="button"
              className="btn btn-paint"
              disabled={paintLaterPoints.every((point) => point.status === "done") || painting}
              onClick={runPaintLater}
            >
              {painting ? "Running…" : "Run queued paints"}
            </button>
          </div>
          {paintMsg && (
            <div className="hint" style={{ margin: "8px 0 0" }}>{paintMsg}</div>
          )}
        </>
      ) : mapTool === "paint" ? (
        <>
          {paintPreview && !painting && (
            <div className="btn-row">
              <button
                type="button"
                className="btn btn-paint"
                onClick={() => void savePaintPreview()}
              >
                Retry save to Confirmed buildings
              </button>
              <button
                type="button"
                className="btn btn-reset"
                onClick={() => clearPaintState()}
              >
                Discard
              </button>
            </div>
          )}
          {paintMsg && (
            <div className="hint" style={{ margin: "8px 0 0" }}>{paintMsg}</div>
          )}
        </>
      ) : (
        <>
          <div className="control-stack">
            <div className="field-label">
            </div>
            <label className="field-label" htmlFor="scan-size">
              Size <b>{scanRadius * 2} × {scanRadius * 2} m</b>
              {multiMode && plannedCircles.length > 0 ? " · next square" : ""}
            </label>
            <input
              id="scan-size"
              className="range"
              type="range"
              min={SCAN_RADIUS_MIN}
              max={SCAN_RADIUS_MAX}
              step={50}
              value={scanRadius}
              disabled={scanning}
              onChange={(e) => setScanRadius(Number(e.target.value))}
            />
          </div>
          {multiMode ? (
            <>
              <div className="coords pill-meta">
                {plannedCircles.length === 0
                  ? "Click the map to place squares"
                  : `${plannedCircles.length} ready`}
              </div>
              {plannedCircles.length > 0 && (
                <ul className="circle-list">
                  {plannedCircles.map((c, i) => (
                    <li key={c.id}>
                      <span>
                        #{i + 1} · {c.radius} m · {c.center[0].toFixed(4)}, {c.center[1].toFixed(4)}
                      </span>
                      <button
                        type="button"
                        className="btn-link"
                        disabled={scanning}
                        onClick={() =>
                          setPlannedCircles((prev) => prev.filter((x) => x.id !== c.id))
                        }
                      >
                        Remove
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              <div className="btn-row">
                <button
                  className="btn btn-scan"
                  onClick={handleScan}
                  disabled={
                    scanning ||
                    merging ||
                    painting ||
                    plannedCircles.length === 0 ||
                    plannedCircles.every((c) => c.radius <= 0)
                  }
                >
                  {scanning
                    ? "Scanning…"
                    : `Scan ${plannedCircles.length || ""} square${plannedCircles.length === 1 ? "" : "s"}`}
                </button>
                <button
                  type="button"
                  className="btn btn-erase"
                  disabled={
                    scanning ||
                    merging ||
                    painting ||
                    plannedCircles.length === 0 ||
                    plannedCircles.every((c) => c.radius <= 0)
                  }
                  onClick={() => setConfirmErase(true)}
                >
                  {merging ? "Erasing…" : "Erase"}
                </button>
                <button
                  type="button"
                  className="btn btn-reset"
                  disabled={!canUndoMapAction || scanning || merging || painting}
                  onClick={handleMapUndo}
                >
                  Undo
                </button>
              </div>
              {plannedCircles.length > 0 && (
                <button
                  className="btn btn-reset"
                  style={{ marginTop: 8 }}
                  disabled={scanning || merging}
                  onClick={() => setPlannedCircles([])}
                >
                  Clear squares
                </button>
              )}
            </>
          ) : (
            <>
              <div className="coords pill-meta mono">
                center {scanCenter[0].toFixed(4)}, {scanCenter[1].toFixed(4)}
              </div>
              <div className="btn-row">
                <button
                  className="btn btn-scan"
                  onClick={handleScan}
                  disabled={scanning || merging || scanRadius <= 0}
                >
                  {scanning ? "Scanning…" : "Scan square"}
                </button>
                <button
                  type="button"
                  className="btn btn-erase"
                  disabled={scanning || merging || scanRadius <= 0}
                  onClick={() => setConfirmErase(true)}
                >
                  {merging ? "Erasing…" : "Erase"}
                </button>
                <button
                  type="button"
                  className="btn btn-reset"
                  disabled={!canUndoMapAction || scanning || merging || painting}
                  onClick={handleMapUndo}
                >
                  Undo
                </button>
              </div>
            </>
          )}
          {/* Scans take ~30s and this line is the only progress signal, so it is
              announced instead of silently appearing. */}
          <div className="hint" style={{ margin: displayScanMsg ? "8px 0 0" : 0 }} role="status" aria-live="polite">
            {displayScanMsg}
          </div>
          {displayScanMsg &&
            /password authentication|database (password|connection)|could not connect to the database|DATABASE_URL/i.test(
              displayScanMsg,
            ) && (
              <div
                className="hint"
                role="alert"
                style={{
                  margin: "8px 0 0",
                  padding: "8px 10px",
                  borderRadius: 8,
                  border: "1px solid rgba(255, 107, 122, 0.45)",
                  background: "rgba(90, 20, 28, 0.55)",
                  color: "#ffc9cf",
                }}
              >
                Postgres rejected the review API credentials. Confirm{" "}
                <code>DATABASE_MODE=local</code> in <code>.env</code>, run{" "}
                <code>npm run db:start</code>, restart <code>npm run dev</code>, then click Retry
                on the map banner.
              </div>
            )}
          {displayScanMsg &&
            /segmentation backend|unreachable|502|CV-Scan|ECONNREFUSED|Failed to fetch/i.test(
              displayScanMsg,
            ) && (
              <div
                className="hint"
                role="alert"
                style={{
                  margin: "8px 0 0",
                  padding: "8px 10px",
                  borderRadius: 8,
                  border: "1px solid rgba(255, 107, 122, 0.45)",
                  background: "rgba(90, 20, 28, 0.55)",
                  color: "#ffc9cf",
                }}
              >
                SAM 3 / CV-Scan is not reachable on port 8000. Start the sibling{" "}
                <strong>CV-Scan-Satellite</strong> backend (
                <code>npm run dev:sam3</code> from this repo, with{" "}
                <code>CVSCAN_DIR</code> and <code>HF_TOKEN</code> set). Review and export still
                work without it.
              </div>
            )}
          {scanCount > 0 && (
            <button type="button" className="btn-link primary" onClick={downloadScanGeoJSON}>
              <Icon name="download" /> Download footprints (GeoJSON)
            </button>
          )}
        </>
      )}

      <ConfirmDialog
        open={confirmErase}
        title={eraseTargets > 1 ? `Erase buildings in ${eraseTargets} squares?` : "Erase buildings in this square?"}
        body="Every footprint inside the placed square is rejected and disappears from the map. Use Undo next to Erase to restore the last erase (or scan) in one step."
        confirmLabel="Erase"
        destructive
        onCancel={() => setConfirmErase(false)}
        onConfirm={() => {
          setConfirmErase(false);
          handleEraseCircle();
        }}
      />
    </section>
  );
}
