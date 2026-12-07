/** Shared types for scan jobs, map tools and review records. */

/** Loose property bag read from GeoJSON feature `properties` (ids, scores, etc.). */
export type SelProps = Record<string, unknown>;

/**
 * One row in the post-scan review list — a building the scanner or paint tool found
 * but a human has not yet accepted or rejected.
 */
export interface QueueRow {
  /** Optimistic concurrency token supplied by the shared service. */
  revision?: string;
  /** Database detection id. */
  id: number;
  /** Building centroid latitude (degrees). */
  lat: number;
  /** Building centroid longitude (degrees). */
  lng: number;
  /** Model confidence score, if the detector provided one. */
  confidence: number | null;
  /** Footprint area in square meters, if computed. */
  area_m2: number | null;
  /** Which CV model or tool created this detection (e.g. scan model id, `"paint"`). */
  model: string;
}

/** Reviewer verdict on a single detection; persisted via the detections API. */
export type Decision = "confirmed" | "rejected";

/** Accept/reject choices for this session, keyed by detection id. */
export type DecisionMap = Record<number, Decision>;

/**
 * One undo step. `ids` is a single detection for Y/N, or every remaining id for
 * "accept all" — both restore to `pending` in one batch call. `index` is the
 * queue position focus returns to.
 */
export interface HistoryEntry {
  ids: number[];
  index: number;
}

/** Review list ordering: database id, lowest confidence first, or largest area first. */
export type QueueSort = "id" | "confidence" | "area";

/**
 * Which map-click mode is active. Drives sidebar UI and what a map click does:
 * - `point` — GPS tool: drop a coordinate
 * - `multipoint` — place several roof points, then batch-paint
 * - `paint` — click one roof, preview the roof outline, save manually (Paint now)
 * - `paintlater` — drop a pinpoint and segment it after the review session
 * - `single` — one scan square at a time
 * - `multi` — queue several squares (A, B, C…) scanned sequentially
 * - `select` — choose a yellow Grid Review cell to inspect next (no map edits)
 * - `click` — Point tool: select buildings without placing scans or points
 * - `circle` — drag a circle to select every visible footprint inside it
 */
export type MapTool =
  | "point"
  | "multipoint"
  | "paint"
  | "paintlater"
  | "single"
  | "multi"
  | "select"
  | "click"
  | "circle";

/** A scan square waiting in the multi-scan queue (center + radius in meters). */
export interface PlannedCircle {
  /** Stable list key; not sent to the API. */
  id: number;
  center: [number, number]; // [lat, lng]
  /** Half-edge of the square scan in meters (matches `scanRadius` when placed). */
  radius: number;
}

/** A roof point waiting in multi-point paint mode (center as [lat, lng]). */
export interface PlannedPoint {
  /** Stable list key for the multi-point UI. */
  id: number;
  center: [number, number]; // [lat, lng]
}
