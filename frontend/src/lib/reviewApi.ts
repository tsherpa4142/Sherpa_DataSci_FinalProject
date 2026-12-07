/** Fetch candidate decisions and sampling-frame records. */

import type { FeatureCollection } from "geojson";
import { API_BASE } from "../config";
import { AREAS, DEFAULT_AREA } from "../areas";
import { loadGeoJSON } from "./loadGeoJSON";
import { apiFetch, getApiArea, humanizeApiError, readApiErrorMessage } from "./apiClient";

/** Allowed review outcomes for a candidate building polygon. */
export type ReviewStatus = "pending" | "confirmed" | "rejected" | "edited";

/** Aggregate counts returned by GET `/api/stats`. */
export interface Stats {
  pending?: number;
  confirmed?: number;
  rejected?: number;
  edited?: number;
  total?: number;
}

/**
 * Load candidate buildings for map review.
 *
 * @returns Live API GeoJSON with per-feature status, or static `candidates.geojson`
 *          (all pending) when the API is unreachable.
 * @sideEffects Network fetch; may read static file via loadGeoJSON.
 */
export async function fetchCandidates(): Promise<FeatureCollection> {
  try {
    const res = await apiFetch(`${API_BASE}/candidates`);
    if (res.ok) return (await res.json()) as FeatureCollection;
  } catch {
    /* fall through to static file */
  }
  const area = AREAS[getApiArea()] ?? AREAS[DEFAULT_AREA];
  return loadGeoJSON(area.layers.candidates);
}

/**
 * Record a human review decision for one candidate.
 *
 * @param candidateId - Stable id from candidate feature properties.
 * @param status - New review status.
 * @param note - Optional free-text note stored with the decision.
 * @returns `true` if the server accepted the POST.
 * @sideEffects Persists review state on the backend.
 */
export async function postReview(
  candidateId: string,
  status: ReviewStatus,
  note?: string
): Promise<boolean> {
  try {
    const res = await apiFetch(`${API_BASE}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ candidate_id: candidateId, status, note }),
    });
    return res.ok;
  } catch {
    return false;
  }
}

/**
 * Fetch review progress counts.
 *
 * @returns Stats object or `null` on failure (UI should tolerate missing stats).
 */
export async function fetchStats(): Promise<Stats | null> {
  try {
    const res = await apiFetch(`${API_BASE}/stats`);
    if (res.ok) return (await res.json()) as Stats;
  } catch {
    /* ignore */
  }
  return null;
}

/** Household counts grouped by sampling stratum (reference vs non-reference). */
export interface FrameStats {
  by_stratum: Record<string, number>;
  total: number;
  drift?: {
    missing_from_frame: number;
    stale_in_frame: number;
  };
  last_build?: {
    built_at: string | null;
    total_rows: number;
    added_rows: number;
    removed_rows: number;
    by_source?: Record<string, number>;
    note?: string | null;
  } | null;
}

export interface FrameDriftItem {
  drift: string;
  detection_id: number | null;
  household_id: number | null;
  lng: number | null;
  lat: number | null;
}

/**
 * Load georeferenced household frame polygons for map overlay.
 *
 * @returns FeatureCollection or `null` if the API is unavailable.
 */
export async function fetchHouseholds(): Promise<FeatureCollection | null> {
  try {
    const res = await apiFetch(`${API_BASE}/households`);
    if (res.ok) return (await res.json()) as FeatureCollection;
  } catch {
    /* ignore */
  }
  return null;
}

/**
 * Fetch summary counts for the household sampling frame.
 *
 * @returns FrameStats or `null` on failure.
 */
export async function fetchFrameStats(): Promise<FrameStats | null> {
  try {
    const res = await apiFetch(`${API_BASE}/frame-stats`);
    if (res.ok) return (await res.json()) as FrameStats;
  } catch {
    /* ignore */
  }
  return null;
}

/**
 * List frame drift rows from view ``v_frame_drift``.
 */
export async function fetchFrameDrift(limit = 200): Promise<FrameDriftItem[]> {
  try {
    const res = await apiFetch(`${API_BASE}/frame/drift?limit=${limit}`);
    if (!res.ok) return [];
    const body = (await res.json()) as { items?: FrameDriftItem[] };
    return body.items ?? [];
  } catch {
    return [];
  }
}

export type FrameRebuildResult = {
  ok: boolean;
  by_stratum?: Record<string, number>;
  total?: number;
  drift?: FrameStats["drift"];
  last_build?: FrameStats["last_build"];
  error?: string;
};

/**
 * Rebuild the household sampling frame from live confirmed detections.
 * Calls POST `/api/frame/rebuild` (runs enumerate_frame on the server).
 */
export async function rebuildFrame(): Promise<FrameRebuildResult> {
  try {
    const res = await apiFetch(`${API_BASE}/frame/rebuild`, { method: "POST" });
    // Read through the shared parser: a raw res.text() here leaked whole libpq
    // connection dumps (and HTML error pages) into the sidebar status line.
    if (!res.ok) return { ok: false, error: await readApiErrorMessage(res) };
    const body = (await res.json()) as FrameRebuildResult;
    return {
      ok: true,
      by_stratum: body.by_stratum,
      total: body.total,
      drift: body.drift,
      last_build: body.last_build,
    };
  } catch (e) {
    return { ok: false, error: humanizeApiError(String(e)) };
  }
}
