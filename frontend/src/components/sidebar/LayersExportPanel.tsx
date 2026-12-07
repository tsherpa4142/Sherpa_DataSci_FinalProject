/** Control layer visibility, review-grid navigation, imports and exports. */

import { useState, type MutableRefObject, type ReactNode } from "react";
import { CONFIRMED_COLOR } from "../../config";
import { downloadExportUrl } from "../../lib/confirmedExport";
import {
  CONFIRMED_GDB_URL,
  CONFIRMED_GEOJSON_URL,
  CONFIRMED_GPKG_URL,
  HOUSEHOLDS_CSV_URL,
  type DetectionStats,
} from "../../lib/detectionsApi";
import type { GridReviewSummary } from "../../lib/gridReviewApi";
import type { ImportMode } from "../../lib/importConfirmedGeoJSON";
import Icon from "../Icon";
import GridReviewPanel from "./GridReviewPanel";

export interface LayersExportPanelProps {
  detStats: DetectionStats | null;
  showPaintApproval: boolean;
  setShowPaintApproval: (v: boolean) => void;
  paintApprovalCount: number | null;
  showConfirmed: boolean;
  setShowConfirmed: (v: boolean) => void;
  batchScanDoneCount: number | null;
  gridReviewEnabled: boolean;
  setGridReviewMode: (v: boolean) => void;
  gridReviewLoading: boolean;
  gridLoadError: string | null;
  gridActionError: string | null;
  gridActiveId: string | null;
  gridBusy: boolean;
  gridSummary: GridReviewSummary | null;
  gridSectionStatus: (cellId: string | null) => "pending" | "ai_reviewed" | "complete" | null;
  onOpenGridActions: () => void;
  onFocusGridSection: (cellId: string) => boolean;
  onUndoGridSectionComplete: () => void;
  onNextUnreviewedGridSection: () => void;
  onNextFlaggedGridSection: () => void;
  importFileRef: MutableRefObject<HTMLInputElement | null>;
  importBusy: boolean;
  importMsg: string | null;
  importPending: { collection: unknown; fileName: string } | null;
  setImportPending: (v: null) => void;
  importMode: ImportMode;
  setImportMode: (m: ImportMode) => void;
  onImportFileSelected: (file: File | null) => void;
  onNativeImport?: () => void;
  runConfirmedImport: (collection: unknown, mode: ImportMode) => void;
  frameRebuildBusy: boolean;
  frameRebuildMsg: string | null;
  onRebuildFrame: () => void;
  /** After a successful File Geodatabase download — open the ArcGIS guide tab. */
  onAfterGdbDownload?: () => void;
}

export function Toggle({
  label,
  color,
  count,
  checked,
  onChange,
}: {
  label: string;
  color?: string;
  count?: number | null;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <label className="toggle">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span className="switch" aria-hidden="true" />
      {color && <span className="legend-dot" style={{ background: color }} aria-hidden="true" />}
      <span className="label">{label}</span>
      {count !== undefined && <span className="count">{count == null ? "—" : count.toLocaleString()}</span>}
    </label>
  );
}

export default function LayersExportPanel(props: LayersExportPanelProps): ReactNode {
  /** URL currently being fetched, so its button can show progress. */
  const [downloadingUrl, setDownloadingUrl] = useState<string | null>(null);

  async function saveExport(url: string, fallbackName: string) {
    setDownloadingUrl(url);
    try {
      const res = await downloadExportUrl(url, fallbackName);
      if (!res.ok) {
        alert(`Download failed — ${res.error}`);
        return;
      }
      if (!res.cancelled && url === CONFIRMED_GDB_URL) {
        props.onAfterGdbDownload?.();
      }
    } finally {
      setDownloadingUrl(null);
    }
  }

  const {
    detStats,
    showPaintApproval,
    setShowPaintApproval,
    paintApprovalCount,
    showConfirmed,
    setShowConfirmed,
    batchScanDoneCount,
    gridReviewEnabled,
    setGridReviewMode,
    gridReviewLoading,
    gridLoadError,
    gridActionError,
    gridActiveId,
    gridBusy,
    gridSummary,
    gridSectionStatus,
    onOpenGridActions,
    onFocusGridSection,
    onUndoGridSectionComplete,
    onNextUnreviewedGridSection,
    onNextFlaggedGridSection,
    importFileRef,
    importBusy,
    importMsg,
    importPending,
    setImportPending,
    importMode,
    setImportMode,
    onImportFileSelected,
    runConfirmedImport,
    frameRebuildBusy,
    frameRebuildMsg,
    onRebuildFrame,
  } = props;

  return (
    <section className="card">
      <div className="card-title">Layers</div>
      <div className="layer-list">
        <Toggle
          label="Manually added structures for approval"
          color="#fbbf24"
          count={paintApprovalCount}
          checked={showPaintApproval}
          onChange={setShowPaintApproval}
        />
        <Toggle
          label="Confirmed buildings"
          color={CONFIRMED_COLOR}
          count={detStats?.confirmed ?? 0}
          checked={showConfirmed}
          onChange={setShowConfirmed}
        />
        <Toggle
          label="Review scanned cells"
          color="#f59e0b"
          count={gridReviewEnabled ? (gridSummary?.pending ?? null) : batchScanDoneCount}
          checked={gridReviewEnabled}
          onChange={(v) => void setGridReviewMode(v)}
        />
      </div>
      {gridReviewEnabled && (
        <GridReviewPanel
          loading={gridReviewLoading}
          loadError={gridLoadError}
          actionError={gridActionError}
          activeId={gridActiveId}
          busy={gridBusy}
          summary={gridSummary}
          sectionStatus={gridSectionStatus}
          onOpenActions={onOpenGridActions}
          onFocusCell={onFocusGridSection}
          onUndoComplete={onUndoGridSectionComplete}
          onNextUnreviewed={onNextUnreviewedGridSection}
          onNextFlagged={onNextFlaggedGridSection}
        />
      )}
      <div className="export-row">
        <button
          type="button"
          className="btn-link primary export-btn"
          disabled={downloadingUrl === CONFIRMED_GDB_URL}
          onClick={() => void saveExport(CONFIRMED_GDB_URL, "confirmed_buildings.gdb.zip")}
        >
          <Icon name="download" />{" "}
          {downloadingUrl === CONFIRMED_GDB_URL
            ? "Preparing…"
            : "File Geodatabase (For ArcGIS)"}
        </button>
        <button
          type="button"
          className="btn-link primary export-btn"
          disabled={downloadingUrl === CONFIRMED_GPKG_URL}
          onClick={() => void saveExport(CONFIRMED_GPKG_URL, "confirmed_buildings.gpkg")}
        >
          <Icon name="download" />{" "}
          {downloadingUrl === CONFIRMED_GPKG_URL ? "Preparing…" : "GeoPackage"}
        </button>
        <button
          type="button"
          className="btn-link primary export-btn"
          disabled={downloadingUrl === CONFIRMED_GEOJSON_URL}
          onClick={() => void saveExport(CONFIRMED_GEOJSON_URL, "confirmed_buildings.geojson")}
        >
          <Icon name="download" />{" "}
          {downloadingUrl === CONFIRMED_GEOJSON_URL ? "Preparing…" : "GeoJSON"}
        </button>
        <button
          type="button"
          className="btn-link primary export-btn"
          disabled={importBusy}
          onClick={() => importFileRef.current?.click()}
        >
          <Icon name="upload" /> Upload JSON
        </button>
        <button
          type="button"
          className="btn-link primary export-btn"
          disabled={downloadingUrl === HOUSEHOLDS_CSV_URL}
          onClick={() => void saveExport(HOUSEHOLDS_CSV_URL, "households.csv")}
        >
          <Icon name="download" />{" "}
          {downloadingUrl === HOUSEHOLDS_CSV_URL ? "Preparing…" : "Households CSV"}
        </button>
        <button
          type="button"
          className="btn-link primary export-btn"
          disabled={frameRebuildBusy}
          onClick={onRebuildFrame}
        >
          {frameRebuildBusy ? "Rebuilding…" : "Rebuild frame"}
        </button>
      </div>
      {frameRebuildMsg && (
        <p className="hint" style={{ margin: "8px 0 0" }} role="status" aria-live="polite">
          {frameRebuildMsg}
        </p>
      )}
      <input
        ref={importFileRef}
        type="file"
        accept=".json,.geojson,application/geo+json,application/json"
        style={{ display: "none" }}
        onChange={(e) => void onImportFileSelected(e.target.files?.[0] ?? null)}
      />
      {importPending && (
        <div className="import-prompt" style={{ marginTop: 10 }}>
          <p className="hint" style={{ margin: "0 0 8px" }}>
            Import <strong>{importPending.fileName}</strong>
            {(detStats?.total ?? 0) > 0
              ? ` — database already has ${(detStats?.total ?? 0).toLocaleString()} detections.`
              : "."}
            {" "}Choose how to apply:
          </p>
          <div className="btn-row" style={{ gap: 12, flexWrap: "wrap", marginBottom: 8 }}>
            <label className="hint" style={{ margin: 0, display: "flex", alignItems: "center", gap: 6 }}>
              <input
                type="radio"
                name="import-mode"
                checked={importMode === "merge"}
                onChange={() => setImportMode("merge")}
              />
              Merge by det_id (previous versions saved in history)
            </label>
            <label className="hint" style={{ margin: 0, display: "flex", alignItems: "center", gap: 6 }}>
              <input
                type="radio"
                name="import-mode"
                checked={importMode === "overwrite"}
                disabled={(detStats?.total ?? 0) > 0}
                onChange={() => setImportMode("overwrite")}
              />
              Initialize empty database only (existing data is protected)
            </label>
          </div>
          <div className="btn-row" style={{ gap: 8 }}>
            <button
              type="button"
              className="btn btn-confirm"
              disabled={importBusy}
              onClick={() =>
                void runConfirmedImport(importPending.collection, importMode)
              }
            >
              {importBusy ? "Importing…" : "Confirm import"}
            </button>
            <button
              type="button"
              className="btn btn-reset"
              disabled={importBusy}
              onClick={() => setImportPending(null)}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
      {/* Import can take a while and its only feedback is this line, so it is
          announced rather than left as a silent visual change. */}
      <p className="hint" style={{ margin: importMsg ? "8px 0 0" : 0 }} role="status" aria-live="polite">
        {importMsg}
      </p>
    </section>
  );
}
