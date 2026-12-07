/** Use the same confirmed-footprint fields for the GeoJSON download and table preview. */

import type { Feature, FeatureCollection } from "geojson";
import { apiFetch, humanizeApiError, readApiErrorMessage } from "./apiClient";

export interface ConfirmedExportProps {
  id?: number;
  model?: string | null;
  detector?: string | null;
  confidence?: number | null;
  area_m2?: number | null;
  compactness?: number | null;
  scan_id?: number | null;
  lng?: number | null;
  lat?: number | null;
}

export interface ConfirmedExportRow {
  OBJECTID: number;
  det_id: number | null;
  model: string | null;
  confidence: number | null;
  area_m2: number | null;
  compactness: number | null;
  scan_id: number | null;
  lng: number | null;
  lat: number | null;
}

/** Tabular columns for preview tables and CSV (no geometry). */
export const CONFIRMED_TABULAR_COLUMNS = [
  "OBJECTID",
  "det_id",
  "model",
  "confidence",
  "area_m2",
  "compactness",
  "scan_id",
  "lng",
  "lat",
] as const;

function sortByDetId(features: Feature[]): Feature[] {
  return [...features].sort((a, b) => {
    const ai = Number((a.properties as ConfirmedExportProps | null)?.id ?? 0);
    const bi = Number((b.properties as ConfirmedExportProps | null)?.id ?? 0);
    return ai - bi;
  });
}

/** Remap one feature to export property names. */
export function remapConfirmedFeature(
  f: Feature,
  objectId: number,
): Feature & { properties: ConfirmedExportRow } {
  const props = (f.properties ?? {}) as ConfirmedExportProps;
  return {
    ...f,
    properties: {
      OBJECTID: objectId,
      det_id: props.id ?? null,
      model: props.model ?? props.detector ?? null,
      confidence: props.confidence ?? null,
      area_m2: props.area_m2 ?? null,
      compactness: props.compactness ?? null,
      scan_id: props.scan_id ?? null,
      lng: props.lng ?? null,
      lat: props.lat ?? null,
    },
  };
}

/** Build export FeatureCollection matching Download JSON / GPKG shape. */
export function remapConfirmedForExport(
  fc: FeatureCollection,
): FeatureCollection {
  const sorted = sortByDetId(fc.features);
  return {
    type: "FeatureCollection",
    features: sorted.map((f, i) => remapConfirmedFeature(f, i + 1)),
  };
}

/** Extract tabular rows for spreadsheet views (optional limit for small previews). */
export function confirmedTabularRows(
  fc: FeatureCollection,
  limit?: number,
): ConfirmedExportRow[] {
  const rows = remapConfirmedForExport(fc).features.map(
    (f) => f.properties as ConfirmedExportRow,
  );
  return limit != null ? rows.slice(0, limit) : rows;
}

/** Build a small JSON sample (first N features) for the Database page. */
export function confirmedJsonSample(fc: FeatureCollection, limit = 2): string {
  const sample = remapConfirmedForExport({
    type: "FeatureCollection",
    features: sortByDetId(fc.features).slice(0, limit),
  });
  return JSON.stringify(sample, null, 2);
}

/** Filename the server asked for, or null when it did not say. */
export function filenameFromContentDisposition(
  header: string | null,
): string | null {
  if (!header) return null;
  const utf8 = /filename\*=(?:UTF-8|utf-8)''([^;]+)/i.exec(header);
  if (utf8?.[1]) {
    try {
      return decodeURIComponent(utf8[1].trim());
    } catch {
      return utf8[1].trim();
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header);
  return plain?.[1]?.trim() || null;
}

/**
 * Save a server-rendered export (File Geodatabase, GeoPackage, CSV) to disk.
 *
 * A bare `<a href download>` cannot carry the API key / area / reviewer headers
 * `apiFetch` attaches, so those links downloaded a JSON 401 body named
 * like `confirmed.gpkg` — a broken file with no error shown. Fetching the blob keeps
 * the headers and turns a failure into a message the caller can display.
 *
 * @param url - Export endpoint under the API base.
 * @param fallbackName - Filename to use when the response has no
 *   `Content-Disposition`.
 */
export async function downloadExportUrl(
  url: string,
  fallbackName: string,
): Promise<
  | { ok: true; filename: string; cancelled?: boolean }
  | { ok: false; error: string }
> {
  let objectUrl: string | null = null;
  try {
    const res = await apiFetch(url);
    if (!res.ok) return { ok: false, error: await readApiErrorMessage(res) };
    const blob = await res.blob();
    const filename =
      filenameFromContentDisposition(res.headers.get("Content-Disposition")) ??
      fallbackName;
    objectUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = filename;
    a.click();
    return { ok: true, filename };
  } catch (e) {
    return { ok: false, error: humanizeApiError(String(e)) };
  } finally {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
  }
}

/** Download confirmed buildings as GeoJSON using the shared export remap. */
export function downloadConfirmedGeoJSONFile(fc: FeatureCollection): void {
  if (!fc.features.length) return;
  const out = remapConfirmedForExport(fc);
  const now = new Date();
  const stamp =
    `${now.getFullYear()}${String(now.getMonth() + 1).padStart(2, "0")}${String(now.getDate()).padStart(2, "0")}` +
    `_${String(now.getHours()).padStart(2, "0")}${String(now.getMinutes()).padStart(2, "0")}`;
  const blob = new Blob([JSON.stringify(out, null, 2)], {
    type: "application/geo+json",
  });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `ann_arbor_confirmed_buildings_${stamp}.geojson`;
  a.click();
  URL.revokeObjectURL(url);
}
