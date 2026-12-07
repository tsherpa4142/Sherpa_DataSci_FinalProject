/**
 * Build the map-context snapshot the agent backend receives each turn.
 */

import { getApiArea } from "../lib/apiClient";
import type { AgentMapContext } from "./types";
import type { MapTool, PlannedCircle } from "../types";
import type { DetectionStats } from "../lib/detectionsApi";

export interface AgentContextSource {
  mapTool: MapTool;
  scanCenter: [number, number];
  scanRadius: number;
  plannedCircles: PlannedCircle[];
  activeScanCircle: PlannedCircle | null;
  mergeIds: number[];
  focusedDetectionId: number | null;
  viewportBbox: [number, number, number, number] | null;
  gridActiveCellId: string | null;
  gridReviewEnabled: boolean;
  showScan: boolean;
  showConfirmed: boolean;
  showGridWithBuildings: boolean;
  queueLength: number;
  busy: boolean;
  detStats: DetectionStats | null;
}

export function buildAgentMapContext(source: AgentContextSource): AgentMapContext {
  const stats = source.detStats;
  return {
    areaSlug: getApiArea(),
    mapTool: source.mapTool,
    scanCenter: source.scanCenter,
    scanRadiusM: source.scanRadius,
    plannedSquares: source.plannedCircles.map((c) => ({
      center: c.center,
      radiusM: c.radius,
    })),
    activeScanSquare: source.activeScanCircle
      ? { center: source.activeScanCircle.center, radiusM: source.activeScanCircle.radius }
      : null,
    selectedDetectionIds: [...source.mergeIds],
    focusedDetectionId: source.focusedDetectionId,
    viewportBbox: source.viewportBbox,
    gridActiveCellId: source.gridActiveCellId,
    gridReviewEnabled: source.gridReviewEnabled,
    layerVisibility: {
      scan: source.showScan,
      confirmed: source.showConfirmed,
      grid: source.showGridWithBuildings,
    },
    queueLength: source.queueLength,
    busy: source.busy,
    // null when the review API never returned stats — do not invent zeros
    stats: stats
      ? {
          pending: stats.pending,
          confirmed: stats.confirmed,
          rejected: stats.rejected,
          pctScanned: stats.pct_scanned ?? 0,
        }
      : null,
  };
}

/** Resolve scan target from context: active square > scan center > viewport. */
export function resolveScanTarget(ctx: AgentMapContext): {
  center: [number, number];
  radiusM: number;
} | null {
  if (ctx.activeScanSquare) {
    return { center: ctx.activeScanSquare.center, radiusM: ctx.activeScanSquare.radiusM };
  }
  if (ctx.scanCenter) {
    return { center: ctx.scanCenter, radiusM: ctx.scanRadiusM };
  }
  return null;
}
