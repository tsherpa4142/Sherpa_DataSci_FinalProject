/** Validate the fields and geometries of a confirmed-footprint GeoJSON import. */

import { API_BASE } from "../config";
import { apiFetch, readApiErrorMessage } from "./apiClient";

/** Conflict policy when the local DB already has detections. */
export type ImportMode = "merge" | "overwrite";

/** Summary returned by POST `/api/detections/import`. */
export interface ImportResult {
  mode: ImportMode;
  imported: number;
  inserted: number;
  updated: number;
  total_confirmed: number;
  stats?: {
    pending: number;
    confirmed: number;
    rejected: number;
    total: number;
    pct_scanned: number;
  };
}

/**
 * Lightweight client-side check mirroring the export FeatureCollection shape.
 * The API repeats full validation — this rejects obvious bad files early.
 *
 * @throws Error with a human-readable message
 */
export function validateConfirmedExportJson(
  payload: unknown,
): asserts payload is {
  type: "FeatureCollection";
  features: unknown[];
} {
  if (payload === null || typeof payload !== "object") {
    throw new Error("File is not a JSON object");
  }
  const obj = payload as Record<string, unknown>;
  if (obj.type !== "FeatureCollection") {
    throw new Error(
      'JSON must be a GeoJSON FeatureCollection (type="FeatureCollection")',
    );
  }
  if (!Array.isArray(obj.features)) {
    throw new Error("FeatureCollection.features must be an array");
  }
  if (obj.features.length === 0) {
    throw new Error("FeatureCollection has no features to import");
  }
  for (let i = 0; i < Math.min(obj.features.length, 5); i++) {
    const f = obj.features[i] as Record<string, unknown> | null;
    if (!f || f.type !== "Feature") {
      throw new Error(`features[${i}] must be a GeoJSON Feature`);
    }
    const g = f.geometry as Record<string, unknown> | null;
    if (!g || (g.type !== "Polygon" && g.type !== "MultiPolygon")) {
      throw new Error(
        `features[${i}] needs a Polygon or MultiPolygon geometry`,
      );
    }
  }
}

/**
 * Read a File as text and parse JSON.
 * @throws Error for empty file or malformed JSON
 */
export async function readJsonFile(file: File): Promise<unknown> {
  const name = file.name.toLowerCase();
  if (
    file.type &&
    !file.type.includes("json") &&
    !name.endsWith(".json") &&
    !name.endsWith(".geojson")
  ) {
    throw new Error("Please choose a .json or .geojson file");
  }
  const text = await file.text();
  if (!text.trim()) {
    throw new Error("File is empty");
  }
  try {
    return JSON.parse(text) as unknown;
  } catch {
    throw new Error("File is not valid JSON");
  }
}

/**
 * Upload a validated confirmed-buildings FeatureCollection to the review API.
 */
export async function importConfirmedGeoJSON(
  collection: unknown,
  mode: ImportMode,
  expected_revisions?: Record<string, string>,
): Promise<ImportResult> {
  validateConfirmedExportJson(collection);
  const res = await apiFetch(`${API_BASE}/detections/import`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      collection,
      mode,
      ...(expected_revisions !== undefined ? { expected_revisions } : {}),
      confirm_overwrite: mode === "overwrite",
    }),
  });
  if (!res.ok) {
    throw new Error(
      await readApiErrorMessage(res, `Import failed (${res.status})`),
    );
  }
  return (await res.json()) as ImportResult;
}
