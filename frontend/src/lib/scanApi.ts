/** Send scan and paint requests for the selected map area. */

import type { FeatureCollection } from "geojson";
import { API_BASE } from "../config";
import { apiFetch, humanizeApiError, readApiErrorMessage } from "./apiClient";
import { describeJob, runJob } from "./jobsApi";

/** Normalized response from POST `/api/scan` (success or failure). */
export interface ScanResult {
  ok: boolean;
  features: FeatureCollection | null;
  count: number;
  /** DB id of the persisted scan footprint. */
  scanId?: number;
  /** What persistence did with every detection: pending/confirmed vs skipped. */
  stored?: {
    pending: number;
    confirmed?: number;
    skipped?: number;
    by_reason: Record<string, number>;
  };
  error?: string;
}

/**
 * Run a live CV scan over a map area.
 *
 * The review API fetches satellite imagery for the bbox, runs the chosen
 * footprint model (SAM 3), and returns georeferenced GeoJSON (WGS84).
 *
 * @param bbox - `[west, south, east, north]` in decimal degrees.
 * @param model - Model id (e.g. `"sam3"` from `SCAN_MODELS` in config).
 * @param center - Optional scan center `[lat, lng]` for persistence metadata.
 * @param radiusM - Optional scan radius in meters (paired with center).
 * @param autoConfirm - When true, survivors skip the review queue and land as confirmed.
 * @param onStatus - Called with a human-readable progress line while the job waits and runs.
 * @param signal - Optional abort signal: stops polling when the caller starts a
 *   newer scan or the user cancels, so the stale run cannot write its result.
 * @returns ScanResult with features on success; `ok: false` and `error` on failure.
 * @sideEffects Triggers backend imagery fetch, model inference, and DB writes.
 *
 * Runs as a background job rather than one long request: the model needs about
 * 30 seconds, which is long enough for an intermediate proxy to drop the
 * connection and for the browser's retry to start the same scan twice.
 */
export async function runScan(
  bbox: [number, number, number, number],
  model: string,
  center?: [number, number],
  radiusM?: number,
  autoConfirm = false,
  onStatus?: (message: string) => void,
  signal?: AbortSignal
): Promise<ScanResult> {
  type ScanPayload = FeatureCollection & {
    count: number;
    scan_id?: number;
    stored?: {
      pending: number;
      confirmed?: number;
      skipped?: number;
      by_reason: Record<string, number>;
    };
  };

  const outcome = await runJob<ScanPayload>(
    "/jobs/scan",
    { bbox, model, center, radius_m: radiusM, auto_confirm: autoConfirm },
    {
      parse: (r) => r as ScanPayload,
      onProgress: (job) => {
        const line = describeJob(job);
        if (line) onStatus?.(line);
      },
      signal,
    }
  );

  if (!outcome.ok || !outcome.result) {
    return { ok: false, features: null, count: 0, error: outcome.error ?? "scan failed" };
  }
  const fc = outcome.result;
  return {
    ok: true,
    features: fc,
    count: fc.count ?? fc.features.length,
    scanId: fc.scan_id,
    stored: fc.stored,
  };
}

/**
 * Undo a persisted scan: delete its untouched detections and coverage row.
 * Includes results initially saved as confirmed; later review or edits block undo.
 *
 * @param scanId - `scanned_area.id` returned from a successful scan.
 * @returns Counts on success, or `{ ok: false, error }` (including the blocked-
 *   after-review message from the API).
 */
export async function undoScan(
  scanId: number
): Promise<
  | { ok: true; scanId: number; removedDetections: number }
  | { ok: false; error: string }
> {
  try {
    const res = await apiFetch(`${API_BASE}/scans/${scanId}/undo`, {
      method: "POST",
    });
    if (!res.ok) return { ok: false, error: await readApiErrorMessage(res) };
    const data = (await res.json()) as {
      scan_id: number;
      removed_detections: number;
      removed_scanned_area: boolean;
    };
    return {
      ok: true,
      scanId: data.scan_id,
      removedDetections: data.removed_detections ?? 0,
    };
  } catch (e) {
    return { ok: false, error: humanizeApiError(String(e)) };
  }
}
