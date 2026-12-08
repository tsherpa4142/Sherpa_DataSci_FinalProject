/** Preview export records, download GIS layers and inspect saved review activity. */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FeatureCollection } from "geojson";
import "./documentation.css";
import "./database.css";
import { API_BASE } from "../config";
import {
  confirmedTabularRows,
  downloadConfirmedGeoJSONFile,
  downloadExportUrl,
  CONFIRMED_TABULAR_COLUMNS,
  type ConfirmedExportRow,
} from "../lib/confirmedExport";
import {
  CONFIRMED_BUILDINGS_SCHEMA,
  HOUSEHOLDS_SCHEMA,
  PULL_ENDPOINTS,
  downloadTextFile,
  schemaToCsv,
} from "../lib/exportSchemas";
import {
  CONFIRMED_CSV_URL,
  CONFIRMED_GDB_URL,
  CONFIRMED_GPKG_URL,
  fetchDetections,
  fetchDetectionStats,
  HOUSEHOLDS_CSV_URL,
} from "../lib/detectionsApi";
import {
  fetchFrameDrift,
  fetchFrameStats,
  fetchHouseholds,
  rebuildFrame,
  type FrameDriftItem,
  type FrameStats,
} from "../lib/reviewApi";
import { getReviewerId, setReviewerId } from "../lib/reviewerId";
import ReviewActivityPanel from "./ReviewActivityPanel";

interface Props {
  onClose: () => void;
  initialSection?: "confirmed" | "activity";
  /** After a successful File Geodatabase download — open the ArcGIS guide. */
  onAfterGdbDownload?: () => void;
}

const SECTIONS = [
  { id: "confirmed", label: "Confirmed Buildings" },
  { id: "households", label: "Households Frame" },
  { id: "activity", label: "Review Activity" },
  { id: "api", label: "Pull API Endpoints" },
] as const;

type SectionId = (typeof SECTIONS)[number]["id"];

const PAGE_SIZES = [50, 100, 250, 500] as const;

interface HouseholdRow {
  household_id: number;
  frame_key: string;
  detection_id: number | null;
  stratum_id: string;
  source: string;
  candidate_id: string | null;
  lng: number;
  lat: number;
}

const HOUSEHOLD_TABULAR_COLUMNS = [
  "household_id",
  "frame_key",
  "detection_id",
  "stratum_id",
  "source",
  "candidate_id",
  "lng",
  "lat",
] as const;

function formatCell(col: string, value: unknown): string {
  if (value == null || value === "") return "";
  if (col === "confidence" || col === "compactness") {
    const n = Number(value);
    return Number.isFinite(n) ? n.toFixed(3) : String(value);
  }
  if (col === "area_m2") {
    const n = Number(value);
    return Number.isFinite(n) ? n.toFixed(1) : String(value);
  }
  if (col === "lng" || col === "lat") {
    const n = Number(value);
    return Number.isFinite(n) ? n.toFixed(6) : String(value);
  }
  return String(value);
}

function householdsTabularRows(fc: FeatureCollection, limit = 25): HouseholdRow[] {
  return fc.features.slice(0, limit).map((f) => {
    const p = (f.properties ?? {}) as Record<string, unknown>;
    return {
      household_id: Number(p.household_id ?? 0),
      frame_key: String(p.frame_key ?? ""),
      detection_id: p.detection_id != null ? Number(p.detection_id) : null,
      stratum_id: String(p.stratum_id ?? ""),
      source: String(p.source ?? ""),
      candidate_id: p.candidate_id != null ? String(p.candidate_id) : null,
      lng: Number(p.lng ?? 0),
      lat: Number(p.lat ?? 0),
    };
  });
}

function householdsJsonSample(fc: FeatureCollection, limit = 2): string {
  const sample: FeatureCollection = {
    type: "FeatureCollection",
    features: fc.features.slice(0, limit),
  };
  return JSON.stringify(sample, null, 2);
}

function downloadHouseholdsGeoJSON(fc: FeatureCollection): void {
  if (!fc.features.length) return;

  const blob = new Blob([JSON.stringify(fc, null, 2)], { type: "application/geo+json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "households.geojson";
  a.click();
  URL.revokeObjectURL(url);
}

function SchemaTable({ schema }: { schema: typeof CONFIRMED_BUILDINGS_SCHEMA }) {
  return (
    <table className="docs-api-table">
      <thead>
        <tr>
          <th>Field</th>
          <th>Type</th>
          <th>Description</th>
        </tr>
      </thead>
      <tbody>
        {schema.map((row) => (
          <tr key={row.field}>
            <td>
              <code>{row.field}</code>
            </td>
            <td>{row.type}</td>
            <td>{row.description}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function PreviewTable({
  columns,
  rows,
}: {
  columns: readonly string[];
  rows: Array<Record<string, unknown>>;
}) {
  if (rows.length === 0) {
    return <p className="db-empty-hint">No rows to preview yet.</p>;
  }
  return (
    <div className="db-preview-wrap">
      <table className="db-preview-table">
        <thead>
          <tr>
            {columns.map((col) => (
              <th key={col}>{col}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {columns.map((col) => (
                <td key={col}>{String(row[col] ?? "")}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Excel-style live grid for all confirmed-building rows from the database. */
function ConfirmedSpreadsheet({ rows }: { rows: ConfirmedExportRow[] }) {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<number>(100);

  const totalPages = Math.max(1, Math.ceil(rows.length / pageSize));

  useEffect(() => {
    if (page > totalPages) setPage(totalPages);
  }, [page, totalPages]);

  const pageRows = useMemo(() => {
    const start = (page - 1) * pageSize;
    return rows.slice(start, start + pageSize);
  }, [rows, page, pageSize]);

  const rangeStart = rows.length === 0 ? 0 : (page - 1) * pageSize + 1;
  const rangeEnd = Math.min(page * pageSize, rows.length);

  if (rows.length === 0) {
    return (
      <p className="db-empty-hint">
        No confirmed buildings in the database yet. Confirm footprints on the map to populate
        this table.
      </p>
    );
  }

  return (
    <div className="db-spreadsheet">
      <div className="db-spreadsheet-toolbar">
        <span>
          Live data — <strong>{rows.length.toLocaleString()}</strong> confirmed building
          {rows.length === 1 ? "" : "s"}
        </span>
        <div className="db-spreadsheet-pager">
          <label>
            Rows{" "}
            <select
              value={pageSize}
              onChange={(e) => {
                setPageSize(Number(e.target.value));
                setPage(1);
              }}
            >
              {PAGE_SIZES.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          <button type="button" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
            ‹ Prev
          </button>
          <span>
            {rangeStart.toLocaleString()}–{rangeEnd.toLocaleString()} of{" "}
            {rows.length.toLocaleString()}
          </span>
          <button
            type="button"
            disabled={page >= totalPages}
            onClick={() => setPage((p) => p + 1)}
          >
            Next ›
          </button>
        </div>
      </div>
      <div className="db-spreadsheet-scroll">
        <table className="db-spreadsheet-table">
          <thead>
            <tr>
              <th className="row-num">#</th>
              {CONFIRMED_TABULAR_COLUMNS.map((col) => (
                <th key={col}>{col}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {pageRows.map((row) => (
              <tr key={row.det_id ?? row.OBJECTID}>
                <td className="row-num">{row.OBJECTID}</td>
                {CONFIRMED_TABULAR_COLUMNS.map((col) => (
                  <td key={col}>{formatCell(col, row[col as keyof ConfirmedExportRow])}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function DatabasePage({ onClose, onAfterGdbDownload, initialSection = "confirmed" }: Props) {
  const [activeId, setActiveId] = useState<SectionId>(initialSection);
  const contentRef = useRef<HTMLDivElement>(null);

  const [loading, setLoading] = useState(true);
  const [confirmedCount, setConfirmedCount] = useState(0);
  const [householdCount, setHouseholdCount] = useState(0);
  const [confirmedFc, setConfirmedFc] = useState<FeatureCollection | null>(null);
  const [householdsFc, setHouseholdsFc] = useState<FeatureCollection | null>(null);
  const [frameStats, setFrameStats] = useState<FrameStats | null>(null);
  const [driftItems, setDriftItems] = useState<FrameDriftItem[]>([]);
  const [reviewerDraft, setReviewerDraft] = useState(() => getReviewerId());
  const [reviewerName, setReviewerName] = useState(() => getReviewerId());
  const [rebuildBusy, setRebuildBusy] = useState(false);
  const [rebuildMsg, setRebuildMsg] = useState<string | null>(null);
  /** URL currently being fetched, so its download button can show progress. */
  const [downloadingUrl, setDownloadingUrl] = useState<string | null>(null);

  /**
   * Pull a server-rendered export through apiFetch. A plain `<a download>`
   * cannot carry the API key / area headers, so those links saved an error body
   * under the export's filename instead of reporting the failure.
   */
  const saveExport = useCallback(async (url: string, fallbackName: string) => {
    setDownloadingUrl(url);
    try {
      const res = await downloadExportUrl(url, fallbackName);
      if (!res.ok) {
        alert(`Download failed — ${res.error}`);
        return;
      }
      if (!res.cancelled && url === CONFIRMED_GDB_URL) {
        onAfterGdbDownload?.();
      }
    } finally {
      setDownloadingUrl(null);
    }
  }, [onAfterGdbDownload]);

  const reloadFrame = useCallback(async () => {
    const [stats, households, drift] = await Promise.all([
      fetchFrameStats(),
      fetchHouseholds(),
      fetchFrameDrift(100),
    ]);
    setFrameStats(stats);
    setHouseholdCount(stats?.total ?? households?.features.length ?? 0);
    setHouseholdsFc(households);
    setDriftItems(drift);
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      const [stats, fStats, confirmed, households, drift] = await Promise.all([
        fetchDetectionStats(),
        fetchFrameStats(),
        fetchDetections("confirmed"),
        fetchHouseholds(),
        fetchFrameDrift(100),
      ]);
      if (cancelled) return;
      setConfirmedCount(stats?.confirmed ?? 0);
      setFrameStats(fStats);
      setHouseholdCount(fStats?.total ?? households?.features.length ?? 0);
      setConfirmedFc(confirmed);
      setHouseholdsFc(households);
      setDriftItems(drift);
      setLoading(false);
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const onRebuildFrame = useCallback(async () => {
    setRebuildBusy(true);
    setRebuildMsg(null);
    try {
      const res = await rebuildFrame();
      if (!res.ok) {
        setRebuildMsg(res.error || "Rebuild failed");
        return;
      }
      await reloadFrame();
      const strata = res.by_stratum
        ? Object.entries(res.by_stratum)
            .map(([k, v]) => `${k}: ${v}`)
            .join(", ")
        : "";
      const missing = res.drift?.missing_from_frame ?? 0;
      const stale = res.drift?.stale_in_frame ?? 0;
      setRebuildMsg(
        `Rebuilt — ${res.total?.toLocaleString() ?? "?"} households` +
          `${strata ? ` (${strata})` : ""}. Drift now: ${missing} missing, ${stale} stale.`,
      );
    } finally {
      setRebuildBusy(false);
    }
  }, [reloadFrame]);

  const saveReviewer = useCallback(() => {
    setReviewerId(reviewerDraft);
    setReviewerDraft(getReviewerId());
    setReviewerName(getReviewerId());
  }, [reviewerDraft]);

  const handleScroll = useCallback(() => {
    const container = contentRef.current;
    if (!container) return;
    const offset = container.scrollTop + 120;
    let current: SectionId = SECTIONS[0].id;
    for (const s of SECTIONS) {
      const el = container.querySelector(`#${s.id}`) as HTMLElement | null;
      if (el && el.offsetTop <= offset) current = s.id;
    }
    setActiveId(current);
  }, []);

  useEffect(() => {
    const el = contentRef.current;
    if (!el) return;
    el.addEventListener("scroll", handleScroll, { passive: true });
    return () => el.removeEventListener("scroll", handleScroll);
  }, [handleScroll]);

  function scrollTo(id: string) {
    const el = contentRef.current?.querySelector(`#${id}`) as HTMLElement | null;
    if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  useEffect(() => {
    if (initialSection === "activity") {
      setActiveId("activity");
      contentRef.current?.querySelector("#activity")?.scrollIntoView({ block: "start" });
    }
  }, [initialSection, loading]);

  const confirmedRows = useMemo(
    () => (confirmedFc ? confirmedTabularRows(confirmedFc) : []),
    [confirmedFc]
  );
  const householdPreview = householdsFc ? householdsTabularRows(householdsFc, 25) : [];
  const householdSample = householdsFc ? householdsJsonSample(householdsFc, 2) : "";
  const missingDrift = frameStats?.drift?.missing_from_frame ?? 0;
  const staleDrift = frameStats?.drift?.stale_in_frame ?? 0;
  const lastBuild = frameStats?.last_build;

  return (
    <div className="docs-page database-page page">
      <div className="docs-topbar">
        <h1>Database</h1>
        <button type="button" className="docs-back-btn" onClick={onClose}>
          &larr; Back to map
        </button>
      </div>

      <div className="docs-layout">
        <nav className="docs-toc">
          <p className="docs-toc-title">Contents</p>
          {SECTIONS.map((s) => (
            <a
              key={s.id}
              href={`#${s.id}`}
              className={activeId === s.id ? "active" : ""}
              onClick={(e) => {
                e.preventDefault();
                scrollTo(s.id);
              }}
            >
              {s.label}
            </a>
          ))}
        </nav>

        <div className="docs-content" ref={contentRef}>
          <div className="docs-inner docs-inner-wide">
            <div className="docs-card docs-card-accent">
              <p style={{ margin: 0 }}>
                Live exports from the <strong>Ann Arbor PostGIS</strong> database (via the
                review API). Preview spreadsheets, rebuild the household frame, inspect drift and
                audit events, or call the pull endpoints below.
              </p>
            </div>

            <div className="db-reviewer-row">
              <label className="hint" style={{ margin: 0 }}>
                Your reviewer name (on this computer)
                <input
                  type="text"
                  value={reviewerDraft}
                  onChange={(e) => setReviewerDraft(e.target.value)}
                  onBlur={saveReviewer}
                  placeholder="e.g. Sherpa or Momi"
                  style={{ marginLeft: 8, minWidth: 140 }}
                />
              </label>
              <button type="button" className="db-download-btn" onClick={saveReviewer}>
                Save
              </button>
            </div>

            {loading && (
              <div className="docs-loading fade-rise" style={{ minHeight: 80 }}>
                <div className="loading-pulse" aria-hidden="true" />
                <p className="hint">Loading confirmed buildings from PostGIS…</p>
              </div>
            )}

            <h2 id="confirmed">
              Confirmed Buildings
              <span className="db-count-badge">{confirmedCount.toLocaleString()} rows</span>
            </h2>
            <p>
              Footprints with confirmed status at the time this page opened. City-grid scans
              grant this status automatically. The review history records later edits.
            </p>

            {!loading && <ConfirmedSpreadsheet rows={confirmedRows} />}

            <div className="db-section-actions">
              <button
                type="button"
                className="db-download-btn"
                disabled={confirmedCount === 0 || downloadingUrl === CONFIRMED_GDB_URL}
                onClick={() => void saveExport(CONFIRMED_GDB_URL, "confirmed_buildings.gdb.zip")}
              >
                {downloadingUrl === CONFIRMED_GDB_URL
                  ? "Preparing…"
                  : "⬇ File Geodatabase (For ArcGIS)"}
              </button>
              <button
                type="button"
                className="db-download-btn"
                disabled={!confirmedFc?.features.length}
                onClick={() => confirmedFc && downloadConfirmedGeoJSONFile(confirmedFc)}
              >
                ⬇ GeoJSON
              </button>
              <button
                type="button"
                className="db-download-btn"
                disabled={confirmedCount === 0 || downloadingUrl === CONFIRMED_CSV_URL}
                onClick={() => void saveExport(CONFIRMED_CSV_URL, "confirmed_buildings.csv")}
              >
                {downloadingUrl === CONFIRMED_CSV_URL ? "Preparing…" : "⬇ Download CSV"}
              </button>
              <button
                type="button"
                className="db-download-btn"
                disabled={confirmedCount === 0 || downloadingUrl === CONFIRMED_GPKG_URL}
                onClick={() => void saveExport(CONFIRMED_GPKG_URL, "confirmed_buildings.gpkg")}
              >
                {downloadingUrl === CONFIRMED_GPKG_URL ? "Preparing…" : "⬇ GeoPackage"}
              </button>
            </div>

            <details className="db-schema-details">
              <summary>Column reference (field types)</summary>
              <SchemaTable schema={CONFIRMED_BUILDINGS_SCHEMA} />
              <div className="db-section-actions" style={{ marginTop: 0, padding: "0 14px 14px" }}>
                <button
                  type="button"
                  className="db-download-btn"
                  onClick={() =>
                    downloadTextFile(
                      "confirmed_buildings_schema.csv",
                      schemaToCsv(CONFIRMED_BUILDINGS_SCHEMA)
                    )
                  }
                >
                  ⬇ Download schema CSV
                </button>
              </div>
            </details>

            <h2 id="households">
              Households Frame
              <span className="db-count-badge">{householdCount.toLocaleString()} rows</span>
            </h2>
            <p>
              Stratified sampling frame in PostGIS (<code>household</code> +{" "}
              <code>frame_build</code>), built from confirmed detections and reviewed candidates.
              A supplied reference layer can add unmatched outlines. Rebuild after large review passes.
            </p>

            <div className="db-frame-status">
              <div className="db-frame-status-grid">
                <div>
                  <div className="db-frame-label">Last rebuild</div>
                  <div className="db-frame-value">
                    {lastBuild?.built_at
                      ? new Date(lastBuild.built_at).toLocaleString()
                      : "Never"}
                  </div>
                </div>
                <div>
                  <div className="db-frame-label">Added / removed</div>
                  <div className="db-frame-value">
                    {lastBuild
                      ? `+${lastBuild.added_rows} / −${lastBuild.removed_rows}`
                      : "—"}
                  </div>
                </div>
                <div>
                  <div className="db-frame-label">Drift (missing / stale)</div>
                  <div className="db-frame-value">
                    {missingDrift} / {staleDrift}
                  </div>
                </div>
                <div>
                  <div className="db-frame-label">By source</div>
                  <div className="db-frame-value">
                    {lastBuild?.by_source && Object.keys(lastBuild.by_source).length
                      ? Object.entries(lastBuild.by_source)
                          .map(([k, v]) => `${k}: ${v}`)
                          .join(", ")
                      : "—"}
                  </div>
                </div>
              </div>
              {(missingDrift > 0 || staleDrift > 0) && driftItems.length > 0 && (
                <details className="db-schema-details" style={{ marginTop: 12 }}>
                  <summary>
                    Drift detail ({driftItems.length} row{driftItems.length === 1 ? "" : "s"})
                  </summary>
                  <PreviewTable
                    columns={["drift", "detection_id", "household_id", "lng", "lat"]}
                    rows={driftItems as unknown as Array<Record<string, unknown>>}
                  />
                </details>
              )}
            </div>

            <div className="db-section-actions">
              <button
                type="button"
                className="db-download-btn"
                disabled={rebuildBusy}
                onClick={() => void onRebuildFrame()}
              >
                {rebuildBusy ? "Rebuilding…" : "↻ Rebuild frame now"}
              </button>
            </div>
            {rebuildMsg && <p className="db-empty-hint" role="status">{rebuildMsg}</p>}

            <h3>Field schema</h3>
            <SchemaTable schema={HOUSEHOLDS_SCHEMA} />
            <div className="db-section-actions">
              <button
                type="button"
                className="db-download-btn"
                onClick={() =>
                  downloadTextFile("households_schema.csv", schemaToCsv(HOUSEHOLDS_SCHEMA))
                }
              >
                ⬇ Download schema CSV
              </button>
            </div>

            {householdCount === 0 ? (
              <div className="empty-state">
                <p className="empty-state-title">No households in the frame yet</p>
                <p className="empty-state-hint">
                  Run enumerate_frame after confirming buildings, or use Rebuild frame now.
                </p>
              </div>
            ) : (
              <>
                <h3>Preview (first 25 rows)</h3>
                <PreviewTable
                  columns={HOUSEHOLD_TABULAR_COLUMNS}
                  rows={householdPreview as unknown as Array<Record<string, unknown>>}
                />

                <h3>JSON sample (first 2 features)</h3>
                <pre className="db-json-sample">{householdSample}</pre>
              </>
            )}

            <div className="db-section-actions">
              <button
                type="button"
                className="db-download-btn"
                disabled={!householdsFc?.features.length}
                onClick={() => householdsFc && downloadHouseholdsGeoJSON(householdsFc)}
              >
                ⬇ Download GeoJSON
              </button>
              <button
                type="button"
                className="db-download-btn"
                disabled={householdCount === 0 || downloadingUrl === HOUSEHOLDS_CSV_URL}
                onClick={() => void saveExport(HOUSEHOLDS_CSV_URL, "households.csv")}
              >
                {downloadingUrl === HOUSEHOLDS_CSV_URL ? "Preparing…" : "⬇ Download CSV"}
              </button>
            </div>

            <ReviewActivityPanel reviewerName={reviewerName} />

            <h2 id="api">Pull API Endpoints</h2>
            <p>
              Read-only GET endpoints for programmatic access. Base URL: <code>{API_BASE}</code>{" "}
              (proxied to the review API on port 8001 in development).
            </p>
            <table className="docs-api-table">
              <thead>
                <tr>
                  <th>Endpoint</th>
                  <th>Description</th>
                </tr>
              </thead>
              <tbody>
                {PULL_ENDPOINTS.map((ep) => (
                  <tr key={ep.path}>
                    <td>
                      <code>{ep.path}</code>
                    </td>
                    <td>{ep.description}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}
