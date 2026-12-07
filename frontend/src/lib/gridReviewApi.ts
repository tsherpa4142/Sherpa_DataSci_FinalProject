/** Read grid progress, save review decisions and map them to display states. */

import type { FeatureCollection } from "geojson";
import { API_BASE } from "../config";
import { apiFetch, humanizeApiError, readApiErrorMessage } from "./apiClient";

const GRID_FETCH_MS = 45_000;

/** Walk the batch-scanned cells (the green overlay), not every empty land square. */
export const GRID_REVIEW_SCOPE = "scanned";

function scopedUrl(path: string): string {
  const join = path.includes("?") ? "&" : "?";
  return `${path}${join}scope=${GRID_REVIEW_SCOPE}`;
}

/** Result of a grid mutation: the payload, or a message worth showing. */
export type GridMutation<T> = { ok: true; result: T } | { ok: false; error: string };

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T | null> {
  try {
    const res = await apiFetch(url, {
      ...init,
      signal: AbortSignal.timeout(GRID_FETCH_MS),
    });
    if (res.ok) return (await res.json()) as T;
  } catch {
    /* timeout / network */
  }
  return null;
}

/**
 * POST a grid mutation and keep the reason it failed.
 *
 * Reads (sections, summary) can degrade to `null` because the map is still
 * usable without them. A write cannot: "mark complete" silently doing nothing
 * looks identical to success, and the reviewer moves on believing the section
 * was recorded.
 */
async function postJson<T>(url: string): Promise<GridMutation<T>> {
  try {
    const res = await apiFetch(url, {
      method: "POST",
      signal: AbortSignal.timeout(GRID_FETCH_MS),
    });
    if (!res.ok) return { ok: false, error: await readApiErrorMessage(res) };
    return { ok: true, result: (await res.json()) as T };
  } catch (e) {
    return { ok: false, error: humanizeApiError(String(e)) };
  }
}

export interface GridReviewSummary {
  total: number;
  complete: number;
  ai_reviewed?: number;
  pending: number;
  community_flagged?: number;
  community_reviewed?: number;
  active_id: string | null;
  done: boolean;
}

export interface GridBBox {
  west: number;
  south: number;
  east: number;
  north: number;
}

export interface GridNextResult {
  done: boolean;
  next_id: string | null;
  next_center: { lng: number; lat: number } | null;
  next_bbox: GridBBox | null;
}

export interface GridCompleteResult extends GridNextResult {
  cell_id: string;
  status: "complete";
  reviewer?: string | null;
  completed_at: string | null;
}

/** Community mark on a cell. Separate from pending / automatically reviewed / human-complete. */
export type CommunityStatus = "flagged" | "reviewed";

export interface GridCommunityResult {
  cell_id: string;
  community_status: CommunityStatus | null;
}

export interface GridReopenResult extends GridNextResult {
  cell_id: string;
  status: "pending";
  completed_at: null;
}

export async function fetchGridSections(): Promise<FeatureCollection | null> {
  return fetchJson<FeatureCollection>(scopedUrl(`${API_BASE}/grid-review/sections`));
}

export async function fetchGridSummary(): Promise<GridReviewSummary | null> {
  return fetchJson<GridReviewSummary>(scopedUrl(`${API_BASE}/grid-review/summary`));
}

/** Non-pending cells only; anything missing is pending. */
export type GridReviewState = "pending" | "ai_reviewed" | "complete";

/** Automated review remains distinguishable until a human approves the cell. */
export function gridReviewState(props: Record<string, unknown>): GridReviewState {
  if (props.status !== "complete") return "pending";
  return props.reviewer === "codex" || props.reviewer === "agent" ? "ai_reviewed" : "complete";
}

export interface GridCellStatus {
  status: "pending" | "complete";
  completed_at: string | null;
  reviewer: string | null;
  community_status?: CommunityStatus | null;
}

/** Complete cells plus any cell with a community mark. Anything missing is pending with no community mark. */
export async function fetchGridStatuses(): Promise<Record<string, GridCellStatus> | null> {
  const body = await fetchJson<{ cells: Record<string, GridCellStatus> }>(
    `${API_BASE}/grid-review/statuses`
  );
  return body?.cells ?? null;
}

export async function fetchNextGridSection(): Promise<GridNextResult | null> {
  return fetchJson<GridNextResult>(scopedUrl(`${API_BASE}/grid-review/next`));
}

export async function completeGridSection(
  cellId: string,
  aiReviewed = false
): Promise<GridMutation<GridCompleteResult>> {
  return postJson<GridCompleteResult>(
    scopedUrl(`${API_BASE}/grid-review/sections/${encodeURIComponent(cellId)}/${aiReviewed ? "ai-reviewed" : "complete"}`)
  );
}

export async function reopenGridSection(
  cellId: string
): Promise<GridMutation<GridReopenResult>> {
  return postJson<GridReopenResult>(
    scopedUrl(`${API_BASE}/grid-review/sections/${encodeURIComponent(cellId)}/pending`)
  );
}

/** Flag, record community review, or clear that mark. The name is stored on the server only. */
export async function setCommunityReview(
  cellId: string,
  action: "flag" | "reviewed" | "clear"
): Promise<GridMutation<GridCommunityResult>> {
  const path =
    action === "flag" ? "community-flag" : action === "reviewed" ? "community-reviewed" : "community-clear";
  return postJson<GridCommunityResult>(
    scopedUrl(`${API_BASE}/grid-review/sections/${encodeURIComponent(cellId)}/${path}`)
  );
}

/** Numeric row/column order so r2 comes before r10. */
export function cellSortKey(cellId: string): [number, number, string] {
  const match = /^r(\d+)c(\d+)$/.exec(cellId);
  if (!match) return [1_000_000_000, 1_000_000_000, cellId];
  return [Number(match[1]), Number(match[2]), cellId];
}

export function communityStatusOf(props: Record<string, unknown>): CommunityStatus | null {
  return props.community_status === "flagged" || props.community_status === "reviewed"
    ? props.community_status
    : null;
}

/** Land cells with ≥ minCount confirmed buildings (amber scan-target overlay). */
export async function fetchGridWithBuildings(
  minCount = 1
): Promise<FeatureCollection | null> {
  return fetchJson<FeatureCollection>(
    `${API_BASE}/grid-review/with-buildings?min_count=${minCount}`
  );
}

/**
 * Patch section features to match the server's statuses.
 *
 * Returns the same collection object when nothing changed, so React state and
 * the map's style key stay put on quiet polls.
 */
export function applyGridStatuses(
  sections: FeatureCollection,
  statuses: Record<string, GridCellStatus>
): {
  sections: FeatureCollection;
  changed: boolean;
  complete: number;
  aiReviewed: number;
  communityFlagged: number;
  communityReviewed: number;
} {
  let changed = false;
  let complete = 0;
  let aiReviewed = 0;
  let communityFlagged = 0;
  let communityReviewed = 0;
  const features = sections.features.map((f) => {
    const props = (f.properties ?? {}) as Record<string, unknown>;
    const row = statuses[String(props.id ?? "")];
    const status = row?.status === "complete" ? "complete" : "pending";
    if (status === "complete") complete += 1;
    const completedAt = status === "complete" ? (row?.completed_at ?? null) : null;
    const reviewer = status === "complete" ? (row?.reviewer ?? null) : null;
    if (gridReviewState({ status, reviewer }) === "ai_reviewed") aiReviewed += 1;
    const community = communityStatusOf({ community_status: row?.community_status ?? null });
    if (community === "flagged") communityFlagged += 1;
    if (community === "reviewed") communityReviewed += 1;
    if (
      props.status === status &&
      (props.completed_at ?? null) === completedAt &&
      (props.reviewer ?? null) === reviewer &&
      communityStatusOf(props) === community
    ) {
      return f;
    }
    changed = true;
    return {
      ...f,
      properties: { ...props, status, completed_at: completedAt, reviewer, community_status: community },
    };
  });
  return {
    sections: changed ? { ...sections, features } : sections,
    changed,
    complete,
    aiReviewed,
    communityFlagged,
    communityReviewed,
  };
}

/** Leaflet LatLngBoundsExpression from API bbox: [[south, west], [north, east]]. */
export function bboxToLeafletBounds(
  bbox: GridBBox
): [[number, number], [number, number]] {
  return [
    [bbox.south, bbox.west],
    [bbox.north, bbox.east],
  ];
}
