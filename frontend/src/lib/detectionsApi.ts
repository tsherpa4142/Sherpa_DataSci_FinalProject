import { getApiArea } from "./apiClient";
/** Read and edit footprint records, fetch review history and request exports. */

import type { FeatureCollection } from "geojson";
import { API_BASE } from "../config";
import { apiFetch, humanizeApiError, readApiErrorMessage } from "./apiClient";
import { runJob } from "./jobsApi";
import type { QueueRow } from "../types";

function isAbortError(e: unknown): boolean {
  return (
    (e instanceof DOMException || e instanceof Error) && e.name === "AbortError"
  );
}

/** Aggregate counts from GET `/api/detection-stats` for the scan/review HUD. */
export interface DetectionStats {
  pending: number;
  confirmed: number;
  rejected: number;
  total: number;
  /** Confirmed outlines without a reference match. Null when the reference layer is unavailable. */
  candidate_missing: number | null;
  /** Null in light responses — the server skipped the coverage union. */
  pct_scanned: number | null;
  scans: number;
  /** True when the server skipped coverage and the optional reference comparison. */
  light?: boolean;
}

/** Filter value for GET `/api/detections?status=...`. */
export type DetectionStatus = "pending" | "confirmed" | "rejected";

/** Direct download URL for confirmed buildings as GeoPackage (portable GIS). */
export const CONFIRMED_GPKG_URL = `${API_BASE}/detections/export/confirmed.gpkg`;

/** Direct download URL for confirmed buildings as a zipped File Geodatabase (For ArcGIS). */
export const CONFIRMED_GDB_URL = `${API_BASE}/detections/export/confirmed.gdb.zip`;

/** Direct download URL for confirmed buildings as CSV (no geometry). */
export const CONFIRMED_CSV_URL = `${API_BASE}/detections/export/confirmed.csv`;

/**
 * Server-rendered confirmed GeoJSON (full city, export schema). Prefer this
 * over remapping the viewport-scoped map layer — above ~4000 confirmed the map
 * only holds what is on screen.
 */
export const CONFIRMED_GEOJSON_URL = `${API_BASE}/detections/export/confirmed?format=geojson`;

/** Direct download URL for the household sampling frame as CSV. */
export const HOUSEHOLDS_CSV_URL = `${API_BASE}/households.csv`;

/** Coverage stats from GET `/api/coverage` (union polygon + pct_scanned). */
export interface CoverageStats {
  pct_scanned: number;
  type?: string;
  features?: unknown[];
}

/**
 * Load scanned-coverage summary (percent of city scanned).
 *
 * @returns CoverageStats or `null` on failure.
 */
export async function fetchCoverageStats(): Promise<CoverageStats | null> {
  try {
    const res = await apiFetch(`${API_BASE}/coverage`);
    if (res.ok) return (await res.json()) as CoverageStats;
  } catch {
    /* ignore */
  }
  return null;
}

/**
 * Load stored detection footprints as GeoJSON.
 *
 * @param status - Optional filter by review status.
 * @param bbox - Optional `[west, south, east, north]` viewport filter.
 * @returns FeatureCollection or `null` on failure (never throws).
 */
export async function fetchDetections(
  status?: DetectionStatus,
  bbox?: [number, number, number, number],
  signal?: AbortSignal,
): Promise<FeatureCollection | null> {
  const params = new URLSearchParams();
  if (status) params.set("status", status);
  if (bbox) params.set("bbox", bbox.join(","));
  try {
    const res = await apiFetch(`${API_BASE}/detections?${params}`, { signal });
    if (res.ok) return (await res.json()) as FeatureCollection;
  } catch (e) {
    if (isAbortError(e)) return null;
  }
  return null;
}

/**
 * Review-queue rows for one status, without polygon geometry.
 *
 * @returns Rows, an empty list when the status has none, or `null` on failure.
 */
export async function fetchDetectionSummaries(
  status: DetectionStatus,
  signal?: AbortSignal,
): Promise<QueueRow[] | null> {
  try {
    const res = await apiFetch(
      `${API_BASE}/detections/summary?status=${status}`,
      { signal },
    );
    if (!res.ok) return null;
    const body = (await res.json()) as { rows?: Record<string, unknown>[] };
    return (body.rows ?? []).map((raw) => ({
      id: Number(raw.id),
      ...(raw.revision ? { revision: String(raw.revision) } : {}),
      lat: Number(raw.lat),
      lng: Number(raw.lng),
      confidence: raw.confidence == null ? null : Number(raw.confidence),
      area_m2: raw.area_m2 == null ? null : Number(raw.area_m2),
      model: String(raw.model ?? ""),
    }));
  } catch (e) {
    if (isAbortError(e)) return null;
  }
  return null;
}

/**
 * Apply a single detection decision.
 *
 * @param id - Database detection id.
 * @param action - `"confirm"` | `"reject"` | `"restore"` (undo to pending).
 * @returns `true` if POST succeeded.
 * @sideEffects Updates detection status in the backend database.
 */
export async function decideDetection(
  id: number,
  action: "confirm" | "reject" | "restore",
  revision?: string,
): Promise<boolean> {
  try {
    const receiptKey = `${getApiArea()}:${id}`;
    const res = await apiFetch(`${API_BASE}/detections/${id}/${action}`, {
      method: "POST",
      ...(revision
        ? { headers: { "If-Match": revision || "missing" } }
        : {}),
    });
    if ((revision) && res.ok) {
      const body = await res.json();
      if (body.revision) reviewReceipts.set(receiptKey, body.revision);
    }
    return res.ok;
  } catch {
    return false;
  }
}

/**
 * Batch-update status for many detections (Accept all / Reject all / undo).
 *
 * @param ids - Detection ids to update.
 * @param status - Target status (`"pending"` restores for batch undo).
 * @returns `true` if POST succeeded (empty `ids` returns `true` immediately).
 * @sideEffects Bulk DB update via POST `/api/detections/confirm-batch`.
 */
export const reviewReceipts = new Map<string, string>();

export async function decideBatch(
  ids: number[],
  status: "confirmed" | "rejected" | "pending",
  expected_revisions?: Record<string, string>,
): Promise<boolean> {
  if (ids.length === 0) return true;
  try {
    const area = getApiArea();
    const res = await apiFetch(`${API_BASE}/detections/confirm-batch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ids,
        status,
        ...(expected_revisions
          ? { expected_revisions: expected_revisions || {} }
          : {}),
      }),
    });
    if ((expected_revisions) && res.ok) {
      const body = await res.json();
      for (const [id, rev] of Object.entries(body.revisions || {}))
        reviewReceipts.set(`${area}:${id}`, String(rev));
    }
    return res.ok;
  } catch {
    return false;
  }
}

/**
 * Soft-delete selected buildings and keep the exact history tokens for Undo.
 */
export async function eraseDetections(
  ids: number[],
  expected_revisions?: Record<string, string>,
): Promise<
  | { ok: true; ids: number[]; event_ids: number[] }
  | { ok: false; error: string }
> {
  try {
    const res = await apiFetch(`${API_BASE}/detections/erase`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids, expected_revisions }),
    });
    if (!res.ok) return { ok: false, error: await readApiErrorMessage(res) };
    const data = await res.json();
    return { ok: true, ids: data.ids, event_ids: data.event_ids };
  } catch (e) {
    return { ok: false, error: humanizeApiError(String(e)) };
  }
}

/** Undo only these exact erase events, retaining confirmed vs pending status. */
export async function undoErase(
  eventIds: number[],
): Promise<{ ok: boolean; error?: string }> {
  try {
    const res = await apiFetch(`${API_BASE}/detections/undo-erase`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: eventIds }),
    });
    if (!res.ok) return { ok: false, error: await readApiErrorMessage(res) };
    return { ok: true };
  } catch (e) {
    return { ok: false, error: humanizeApiError(String(e)) };
  }
}

/** Soft-delete roofs in a scan square; center is [latitude, longitude]. */
export async function eraseCircle(
  center: [number, number],
  radiusM: number,
): Promise<
  | { ok: true; erased: number; ids: number[]; event_ids: number[] }
  | { ok: false; error: string }
> {
  try {
    const res = await apiFetch(`${API_BASE}/detections/erase-circle`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ center, radius_m: radiusM }),
    });
    if (!res.ok) return { ok: false, error: await readApiErrorMessage(res) };
    const data = (await res.json()) as {
      erased: number;
      ids: number[];
      event_ids: number[];
    };
    return {
      ok: true,
      erased: data.erased ?? 0,
      ids: data.ids ?? [],
      event_ids: data.event_ids ?? [],
    };
  } catch (e) {
    return { ok: false, error: humanizeApiError(String(e)) };
  }
}

/**
 * Union overlapping footprints into one detection (lowest id kept).
 *
 * @param ids - At least two detection ids to merge.
 * @returns `{ ok: true, merged_id, rejected_ids }` or error message.
 * @sideEffects DB merge: one survivor, others rejected as duplicates.
 */
export async function mergeDetections(
  ids: number[],
  expected_revisions?: Record<string, string>,
): Promise<
  | { ok: true; merged_id: number; rejected_ids: number[] }
  | { ok: false; error: string }
> {
  if (ids.length < 2)
    return { ok: false, error: "select at least two footprints" };
  try {
    const res = await apiFetch(`${API_BASE}/detections/merge`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids, expected_revisions }),
    });
    if (!res.ok) return { ok: false, error: await readApiErrorMessage(res) };
    const data = (await res.json()) as {
      merged_id: number;
      rejected_ids: number[];
    };
    return {
      ok: true,
      merged_id: data.merged_id,
      rejected_ids: data.rejected_ids ?? [],
    };
  } catch (e) {
    return { ok: false, error: humanizeApiError(String(e)) };
  }
}

/**
 * Click-to-segment a building near lat/lng (SAM 3 crop); preview only until saved.
 *
 * @param center - `[lat, lng]` click point on the map.
 * @param radiusM - Crop radius in meters (default 55).
 * @param signal - Optional abort signal so a superseded paint stops polling.
 * @returns Preview feature and candidate mask count, or error.
 * @sideEffects Runs inference on the backend; does not persist until saveManualDetection.
 *
 * Goes through the job queue for the same reason scans do — it runs the same
 * model — and so a paint click waits behind a running scan instead of competing
 * with it for the single loaded model.
 */
export async function paintAt(
  center: [number, number],
  radiusM = 55,
  signal?: AbortSignal,
): Promise<
  | { ok: true; feature: import("geojson").Feature; candidates: number }
  | { ok: false; error: string }
> {
  const runPreview = () =>
    runJob<FeatureCollection & { candidates?: number }>(
      "/jobs/paint",
      { center, radius_m: radiusM },
      {
        parse: (r) => r as FeatureCollection & { candidates?: number },
        signal,
      },
    );
  let outcome = await runPreview();
  // API auto-reload clears the in-memory job registry. A paint preview writes
  // no detections, so retry it once with the same click; scans must not retry
  // this way because their original job may already have saved buildings.
  if (outcome.errorCode === "job_missing" && !signal?.aborted) {
    outcome = await runPreview();
  }
  if (!outcome.ok || !outcome.result) {
    return { ok: false, error: outcome.error ?? "paint failed" };
  }
  const feature = outcome.result.features?.[0];
  if (!feature) return { ok: false, error: "no polygon returned" };
  return { ok: true, feature, candidates: outcome.result.candidates ?? 0 };
}

/**
 * Persist a painted (or hand-drawn) polygon as a building detection.
 *
 * @param geometry - GeoJSON geometry for the footprint.
 * @param opts - Optional `model`, `status`, and `confidence` metadata.
 * @returns Saved feature from the server or error.
 * @sideEffects Inserts a row in the detections table.
 */
export async function saveManualDetection(
  geometry: import("geojson").Geometry,
  opts?: {
    model?: string;
    status?: "pending" | "confirmed";
    confidence?: number | null;
  },
): Promise<
  | { ok: true; feature: import("geojson").Feature }
  | { ok: false; error: string }
> {
  try {
    const res = await apiFetch(`${API_BASE}/detections/manual`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        geometry,
        model: opts?.model ?? "paint",
        status: opts?.status ?? "pending",
        confidence: opts?.confidence ?? null,
      }),
    });
    if (!res.ok) return { ok: false, error: await readApiErrorMessage(res) };
    const feature = (await res.json()) as import("geojson").Feature;
    return { ok: true, feature };
  } catch (e) {
    return { ok: false, error: humanizeApiError(String(e)) };
  }
}

/** Which database the API is pointed at (see `db.database_target` in the backend). */
export interface DatabaseTarget {
  kind: "shared" | "local" | "unset";
  label: string;
  /** False on a read-only local copy: the API refuses edits. */
  writes_allowed: boolean;
}

export interface ApiHealth {
  ok: boolean;
  databaseTarget: DatabaseTarget | null;
}

/** GET `/api/health`: process up, database connects, and which database it is. */
export async function fetchApiHealthInfo(): Promise<ApiHealth> {
  try {
    const res = await apiFetch(`${API_BASE}/health`);
    if (!res.ok) return { ok: false, databaseTarget: null };
    const body = (await res.json()) as { database_target?: DatabaseTarget };
    return { ok: true, databaseTarget: body.database_target ?? null };
  } catch {
    return { ok: false, databaseTarget: null };
  }
}

/**
 * Liveness + database probe for the review API.
 *
 * @returns `true` when GET `/api/health` returns ok (process up and DB connects).
 */
export async function fetchApiHealth(): Promise<boolean> {
  return (await fetchApiHealthInfo()).ok;
}

/** Opaque change tokens; a token that moved means another reviewer (or this one) edited. */
export interface SyncState {
  detections: string;
  grid: string;
}

export async function fetchSyncState(): Promise<SyncState | null> {
  try {
    const res = await apiFetch(`${API_BASE}/sync-state`);
    if (res.ok) return (await res.json()) as SyncState;
  } catch {
    /* offline — next poll retries */
  }
  return null;
}

/**
 * Fetch detection progress stats for the sidebar HUD.
 *
 * @returns DetectionStats or `null` if the API is unreachable.
 */
export async function fetchDetectionStats(opts?: {
  light?: boolean;
  signal?: AbortSignal;
}): Promise<DetectionStats | null> {
  // Light responses skip the coverage union and the optional reference comparison, which
  // each walk every stored geometry. Use them for anything on a timer.
  const query = opts?.light ? "?light=1" : "";
  try {
    const res = await apiFetch(`${API_BASE}/detection-stats${query}`, {
      signal: opts?.signal,
    });
    if (res.ok) return (await res.json()) as DetectionStats;
  } catch (e) {
    if (isAbortError(e)) return null;
  }
  return null;
}

/**
 * Fold a stats response into what the UI already shows.
 *
 * Light responses omit coverage and the optional reference comparison. Overwriting the
 * displayed numbers with their nulls would make those readouts flicker to "—"
 * on every poll, so keep the last known values until a full response arrives.
 */
export function mergeDetectionStats(
  prev: DetectionStats | null,
  next: DetectionStats | null,
): DetectionStats | null {
  if (!next) return prev;
  if (!next.light) return next;
  return {
    ...next,
    candidate_missing:
      next.candidate_missing ?? prev?.candidate_missing ?? null,
    pct_scanned: next.pct_scanned ?? prev?.pct_scanned ?? null,
  };
}

/**
 * Load city area not yet covered by scans (remaining coverage overlay).
 *
 * @returns FeatureCollection polygon(s) or `null` on failure.
 */
export async function fetchCoverageRemaining(): Promise<FeatureCollection | null> {
  try {
    const res = await apiFetch(`${API_BASE}/coverage/remaining`);
    if (res.ok) return (await res.json()) as FeatureCollection;
  } catch {
    /* ignore */
  }
  return null;
}

/** One append-only detection_event row from PostGIS. */
export interface DetectionEventRow {
  id: number;
  detection_id?: number | null;
  action: string;
  from_status: string | null;
  to_status: string | null;
  reason: string | null;
  actor: string;
  payload?: unknown;
  created_at: string | null;
}

export interface DetectionHistoryResponse {
  detection_id: number;
  review_status: string;
  filter_reason: string | null;
  superseded_by: number | null;
  events: DetectionEventRow[];
}

export interface ReviewActivityEvent {
  id: string;
  kind: "building" | "section" | "paint_pin";
  subject_id: string;
  action: string;
  from_status: string | null;
  to_status: string | null;
  reason: string | null;
  actor: string;
  created_at: string;
  record_type: "history" | "latest";
}

export interface ReviewActivityCursor {
  time: string;
  key: string;
}

export interface ReviewActivityPage {
  events: ReviewActivityEvent[];
  reviewers: string[];
  next_cursor: ReviewActivityCursor | null;
}

/** Read shared activity with server-side reviewer filtering and keyset pagination. */
export async function fetchReviewActivity({
  actor,
  actors,
  cursor,
  signal,
}: {
  actor?: string;
  actors?: string[];
  cursor?: ReviewActivityCursor;
  signal?: AbortSignal;
} = {}): Promise<
  { ok: true; page: ReviewActivityPage } | { ok: false; error: string }
> {
  const params = new URLSearchParams({ limit: "50" });
  if (actor) params.set("actor", actor);
  for (const name of actors ?? []) params.append("actors", name);
  if (cursor) {
    params.set("before_time", cursor.time);
    params.set("before_key", cursor.key);
  }
  try {
    const res = await apiFetch(`${API_BASE}/review-activity?${params}`, {
      signal,
    });
    if (!res.ok) return { ok: false, error: await readApiErrorMessage(res) };
    return { ok: true, page: (await res.json()) as ReviewActivityPage };
  } catch (error) {
    return { ok: false, error: humanizeApiError(String(error)) };
  }
}

/** Per-detection audit trail from GET `/api/detections/{id}/history`. */
export async function fetchDetectionHistory(
  id: number,
): Promise<DetectionHistoryResponse | null> {
  try {
    const res = await apiFetch(`${API_BASE}/detections/${id}/history`);
    if (res.ok) return (await res.json()) as DetectionHistoryResponse;
  } catch {
    /* ignore */
  }
  return null;
}

/** Global recent events from GET `/api/detection-events`. */
export async function fetchRecentDetectionEvents(
  limit = 50,
  action?: string,
): Promise<DetectionEventRow[]> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (action) params.set("action", action);
  try {
    const res = await apiFetch(`${API_BASE}/detection-events?${params}`);
    if (!res.ok) return [];
    const body = (await res.json()) as { events?: DetectionEventRow[] };
    return body.events ?? [];
  } catch {
    return [];
  }
}
