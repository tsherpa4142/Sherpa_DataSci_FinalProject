/**
 * ArcGisGuidePage — step-by-step guide for using the File Geodatabase export
 * in ArcGIS Pro after download.
 *
 * Opens as its own brand-nav tab (`/:area/arcgis`) so GIS analysts get clear
 * instructions without hunting through Docs. Layers/Database navigate here
 * after a successful File Geodatabase download.
 *
 * Layout: the shared docs shell (documentation.css) supplies the page chrome;
 * arcgis.css adds the numbered step cards and the sticky checklist rail. The
 * checklist persists per area, because unzipping and adding a layer happens in
 * ArcGIS Pro — the reviewer leaves the tab mid-way and comes back.
 */

import { useCallback, useEffect, useState } from "react";

import { downloadTextFile } from "../lib/exportSchemas";
import "./documentation.css";
import "./arcgis.css";

interface Props {
  /** Area label for the page title (e.g. ann_arbor). */
  areaLabel?: string;
  /** Area slug, namespacing the saved checklist. */
  areaSlug?: string;
  /** Return to the map workspace. */
  onClose: () => void;
  /** Optional: jump to Layers for another download. */
  onDownloadAgain?: () => void;
}

const CHECKLIST = [
  { id: "unzip", label: "Unzipped — a *.gdb folder is on disk" },
  { id: "added", label: "Added confirmed_buildings via Add Data" },
  { id: "aligned", label: "Footprints line up with basemap imagery" },
  { id: "joins", label: "Joins use the stable det_id field" },
] as const;

/**
 * The page content as Markdown, for the Download instructions button.
 *
 * Why a file and not just the page: the person opening the geodatabase in
 * ArcGIS Pro is often not the person who ran the review — the .gdb.zip gets
 * emailed on. Instructions that travel with it beat a link to a localhost app
 * the recipient cannot reach.
 *
 * Kept deliberately next to the JSX below: the two render the same content and
 * must be edited together.
 */
function buildInstructionsMarkdown(areaLabel: string, areaSlug: string): string {
  return `# Open the footprints in ArcGIS Pro

You have a zipped **File Geodatabase** of confirmed building footprints for
**${areaLabel}**. Follow these steps in ArcGIS Pro to open and map the layer.

| | |
| --- | --- |
| Format | File Geodatabase |
| CRS | UTM zone 17N |
| Layer | confirmed_buildings |
| Geometry | MultiPolygon |
| Requires | ArcGIS Pro 3.2 or later |

## 1. Unzip the download

a. Find the file named like \`${areaSlug}_footprints_full_YYYYMMDD.gdb.zip\` in your Downloads folder.
b. Extract (unzip) it. You should get a folder ending in \`.gdb\` — that folder *is* the
   geodatabase. Do not open individual files inside it.
c. Keep the whole \`.gdb\` folder together (move the folder, not loose files inside it).

## 2. Add the layer in ArcGIS Pro

a. Open your project (or create a new Map).
b. Use **Map → Add Data** (or Catalog → right-click Folders → Add Folder Connection to
   the parent of the \`.gdb\`).
c. Browse into the \`.gdb\` folder and add the feature class \`confirmed_buildings\`.
d. The footprints appear as **MultiPolygon** features in the area's projected (UTM)
   coordinate system — they should align with imagery when the map CRS is set correctly.

## Important fields

| Field | Use it for |
| --- | --- |
| \`det_id\` | Stable building id from the review app (joins / QA). Integer64. |
| \`OBJECTID\` | ArcGIS row id for *this* download only — renumbered each export. Prefer \`det_id\` for lasting links. |
| \`lng\` / \`lat\` | WGS84 centroid (useful for labels or GPS checks). |
| \`confidence\`, \`area_m2\`, \`model\` | Detector metadata from the CV review workflow. |
| \`Shape_Area\` / \`Shape_Length\` | Esri-calculated metrics in the layer's projected CRS. |

## Working with the export

**Check the coordinate system.** The File Geodatabase and GeoPackage use WGS 84 / UTM zone 17N (EPSG:32617). GeoJSON uses WGS 84 longitude and latitude (EPSG:4326). Use a projected layer for measurements in meters.

**Requires ArcGIS Pro 3.2 or later.** The layer stores \`det_id\` and \`scan_id\` as
true 64-bit integers, which older Pro builds cannot read. On Pro 3.1 or earlier, use the
GeoPackage download instead.

**If Add Data fails on the .zip.** Some ArcGIS Pro builds open \`.gdb.zip\` directly and
some do not. If yours refuses it, unzip first — that is step 1.

**Check the feature count.** Compare the layer count in Pro to the Confirmed total in
the review app. If they differ, check whether a filter is active or the inventory has changed.

**Pick the right format.** Prefer File Geodatabase (For ArcGIS) for Pro workflows. Use
GeoPackage only when you need a portable single-file format for QGIS or mixed tools.

## Quick checklist

${CHECKLIST.map((c) => `- [ ] ${c.label}`).join("\n")}
`;
}

/** Small inline glyphs — the shared Icon set has no file/geodatabase mark. */
function DatabaseGlyph() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <ellipse cx="12" cy="5.5" rx="7.5" ry="3" stroke="currentColor" strokeWidth="1.6" />
      <path
        d="M4.5 5.5v6c0 1.66 3.36 3 7.5 3s7.5-1.34 7.5-3v-6"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
      <path
        d="M4.5 11.5v7c0 1.66 3.36 3 7.5 3s7.5-1.34 7.5-3v-7"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
    </svg>
  );
}

function CheckGlyph() {
  return (
    <svg width="11" height="11" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M5 12.5l4.5 4.5L19 7"
        stroke="currentColor"
        strokeWidth="3.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/**
 * A code chip that copies its own text.
 *
 * Why: every literal on this page is something the reviewer has to reproduce
 * exactly in another application — a feature-class name, a filename pattern.
 * Retyping them by eye is where the mistakes come from.
 */
function CopyCode({ children }: { children: string }) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) return;
    const t = window.setTimeout(() => setCopied(false), 1400);
    return () => window.clearTimeout(t);
  }, [copied]);

  const copy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(children);
      setCopied(true);
    } catch {
      /* clipboard blocked (non-secure origin) — the text is still selectable */
    }
  }, [children]);

  return (
    <button
      type="button"
      className={`arc-copy${copied ? " is-copied" : ""}`}
      onClick={copy}
      title={copied ? "Copied" : `Copy ${children}`}
    >
      {children}
      <span className="arc-copy-hint">{copied ? "copied" : "copy"}</span>
    </button>
  );
}

/**
 * Full-screen ArcGIS import instructions (same chrome as Docs / Database).
 */
export default function ArcGisGuidePage({
  areaLabel = "this area",
  areaSlug = "default",
  onClose,
  onDownloadAgain,
}: Props) {
  const storageKey = `arcgis-checklist:${areaSlug}`;
  const [done, setDone] = useState<Record<string, boolean>>({});

  // Restore on mount rather than in useState's initializer so a blocked or
  // corrupt localStorage degrades to an empty checklist instead of a crash.
  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(storageKey);
      if (raw) setDone(JSON.parse(raw) as Record<string, boolean>);
    } catch {
      /* unavailable or malformed — start unchecked */
    }
  }, [storageKey]);

  const toggle = useCallback(
    (id: string) => {
      setDone((prev) => {
        const next = { ...prev, [id]: !prev[id] };
        try {
          window.localStorage.setItem(storageKey, JSON.stringify(next));
        } catch {
          /* not persisting is survivable; the toggle still works this session */
        }
        return next;
      });
    },
    [storageKey]
  );

  const completed = CHECKLIST.filter((c) => done[c.id]).length;
  const pct = Math.round((completed / CHECKLIST.length) * 100);

  const downloadInstructions = useCallback(() => {
    downloadTextFile(
      `${areaSlug}_arcgis_import_instructions.md`,
      buildInstructionsMarkdown(areaLabel, areaSlug),
      "text/markdown"
    );
  }, [areaLabel, areaSlug]);

  return (
    <div className="docs-page arcgis-page page">
      <header className="docs-topbar">
        <button type="button" className="docs-back-btn" onClick={onClose}>
          ← Back to map
        </button>
        <h1>Open the footprints in ArcGIS Pro</h1>
        <button
          type="button"
          className="docs-back-btn"
          onClick={downloadInstructions}
          title="Save these instructions as a Markdown file to send with the .gdb.zip"
        >
          ↓ Instructions
        </button>
        {onDownloadAgain && (
          <button type="button" className="docs-back-btn" onClick={onDownloadAgain}>
            Download again
          </button>
        )}
      </header>

      <div className="docs-content">
        <div className="arc-shell">
          <div>
            <div className="arc-hero">
              <div className="arc-hero-icon">
                <DatabaseGlyph />
              </div>
              <div className="arc-hero-text">
                <p>
                  You downloaded a zipped <strong>File Geodatabase</strong> of confirmed
                  building footprints for <strong>{areaLabel}</strong>. Follow these steps
                  in <strong>ArcGIS Pro</strong> to open and map the layer.
                </p>
                <div className="arc-facts">
                  <span className="arc-fact">
                    <b>Format</b> File Geodatabase
                  </span>
                  <span className="arc-fact">
                    <b>CRS</b> UTM zone 17N
                  </span>
                  <span className="arc-fact">
                    <b>Layer</b> confirmed_buildings
                  </span>
                  <span className="arc-fact">
                    <b>Geometry</b> MultiPolygon
                  </span>
                  <span className="arc-fact">
                    <b>Needs</b> ArcGIS Pro 3.2+
                  </span>
                </div>
              </div>
            </div>

            <section className="arc-step" id="unzip">
              <div className="arc-step-num">1</div>
              <div className="arc-step-body">
                <h2>Unzip the download</h2>
                <ol className="arc-substeps">
                  <li>
                    Find the file named like{" "}
                    <CopyCode>ann_arbor_footprints_full_YYYYMMDD.gdb.zip</CopyCode> in your
                    Downloads folder.
                  </li>
                  <li>
                    Extract (unzip) it. You should get a folder ending in <code>.gdb</code>{" "}
                    — that folder <em>is</em> the geodatabase. Do not open individual files
                    inside it.
                  </li>
                  <li>
                    Keep the whole <code>.gdb</code> folder together (move the folder, not
                    loose files inside it).
                  </li>
                </ol>
              </div>
            </section>

            <section className="arc-step" id="add-data">
              <div className="arc-step-num">2</div>
              <div className="arc-step-body">
                <h2>Add the layer in ArcGIS Pro</h2>
                <ol className="arc-substeps">
                  <li>Open your project (or create a new Map).</li>
                  <li>
                    Use <strong>Map → Add Data</strong> (or Catalog → right-click Folders →
                    Add Folder Connection to the parent of the <code>.gdb</code>).
                  </li>
                  <li>
                    Browse into the <code>.gdb</code> folder and add the feature class{" "}
                    <CopyCode>confirmed_buildings</CopyCode>.
                  </li>
                  <li>
                    The footprints appear as <strong>MultiPolygon</strong> features in the
                    area&apos;s projected (UTM) coordinate system — they should align with
                    imagery when the map CRS is set correctly.
                  </li>
                </ol>
              </div>
            </section>

            <h2 className="arc-section-title">Important fields</h2>
            <p className="arc-section-sub">
              Use the detection ID when joining this download to another export.
            </p>
            <table className="docs-api-table">
              <thead>
                <tr>
                  <th>Field</th>
                  <th>Use it for</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>
                    <code>det_id</code>
                  </td>
                  <td>Stable building id from this review app (joins / QA).</td>
                </tr>
                <tr>
                  <td>
                    <code>OBJECTID</code>
                  </td>
                  <td>
                    ArcGIS row id for <em>this</em> download only — renumbered each export.
                    Prefer <code>det_id</code> for lasting links.
                  </td>
                </tr>
                <tr>
                  <td>
                    <code>lng</code> / <code>lat</code>
                  </td>
                  <td>WGS84 centroid (useful for labels or GPS checks).</td>
                </tr>
                <tr>
                  <td>
                    <code>confidence</code>, <code>area_m2</code>, <code>model</code>
                  </td>
                  <td>Detector metadata from the CV review workflow.</td>
                </tr>
                <tr>
                  <td>
                    <code>Shape_Area</code> / <code>Shape_Length</code>
                  </td>
                  <td>Esri-calculated metrics in the layer&apos;s projected CRS.</td>
                </tr>
              </tbody>
            </table>

            <h2 className="arc-section-title">Working with the export</h2>
            <p className="arc-section-sub">
              Check the projection and the feature count before using the layer in an analysis.
            </p>

            <div className="arc-callout is-warn">
              <div className="arc-callout-bar" />
              <div className="arc-callout-text">
                <b>Check the coordinate system</b>
                The File Geodatabase and GeoPackage use WGS 84 / UTM zone 17N (EPSG:32617).
                GeoJSON uses longitude and latitude (EPSG:4326). Use a projected layer to measure in meters.
              </div>
            </div>

            <div className="arc-callout is-warn">
              <div className="arc-callout-bar" />
              <div className="arc-callout-text">
                <b>Requires ArcGIS Pro 3.2 or later</b>
                The layer stores <code>det_id</code> and <code>scan_id</code> as true
                64-bit integers, which older Pro builds cannot read. On Pro 3.1 or
                earlier, use the GeoPackage download instead.
              </div>
            </div>

            <div className="arc-callout is-info">
              <div className="arc-callout-bar" />
              <div className="arc-callout-text">
                <b>If Add Data fails on the .zip</b>
                Some ArcGIS Pro builds open <code>.gdb.zip</code> directly and some do not.
                If yours refuses it, unzip first — that is step 1.
              </div>
            </div>

            <div className="arc-callout">
              <div className="arc-callout-bar" />
              <div className="arc-callout-text">
                <b>Check the feature count</b>
                Clear selections and filters in Pro, then compare the layer count with the current confirmed total. Download a fresh copy if the inventory has changed.
              </div>
            </div>

            <div className="arc-callout">
              <div className="arc-callout-bar" />
              <div className="arc-callout-text">
                <b>Pick the right format</b>
                Prefer <strong>File Geodatabase (For ArcGIS)</strong> for Pro workflows. Use
                GeoPackage only when you need a portable single-file format for QGIS or
                mixed tools.
              </div>
            </div>
          </div>

          <aside className="arc-rail">
            <h2>Quick checklist</h2>
            <div
              className="arc-progress"
              role="progressbar"
              aria-valuenow={completed}
              aria-valuemin={0}
              aria-valuemax={CHECKLIST.length}
              aria-label="Checklist progress"
            >
              <div className="arc-progress-fill" style={{ width: `${pct}%` }} />
            </div>
            <div className="arc-progress-label">
              {completed} of {CHECKLIST.length} done
            </div>

            {CHECKLIST.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`arc-check${done[item.id] ? " is-done" : ""}`}
                onClick={() => toggle(item.id)}
                aria-pressed={!!done[item.id]}
              >
                <span className="arc-check-box">
                  <CheckGlyph />
                </span>
                <span className="arc-check-label">{item.label}</span>
              </button>
            ))}

            <p className="arc-rail-foot">
              Open <strong>Database</strong> to download the layer again or inspect the exported fields.
            </p>
          </aside>
        </div>
      </div>
    </div>
  );
}
