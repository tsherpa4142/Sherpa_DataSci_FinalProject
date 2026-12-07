/** Choose a cell fill and outline from its review and community marks. The active selection can keep its outline with a transparent fill. */

import type { CommunityStatus, GridReviewState } from "./gridReviewApi";

export interface GridCellPaint {
  color: string;
  weight: number;
  fill: boolean;
  fillColor: string;
  fillOpacity: number;
  /** Empty string clears a previous dash. Leaflet merges styles in place. */
  dashArray: string;
}

const YELLOW_FILL = "#fbbf24";
const YELLOW_STROKE = "#f59e0b";
const BLUE_FILL = "#7dd3fc";
const BLUE_STROKE = "#38bdf8";

/**
 * Paint one cell.
 *
 * `community` wins over `status`: a flagged or reviewed cell is yellow or light
 * blue even when the underlying section is already green or purple.
 * `clearFill` is only for the cell the Select tool is inspecting.
 */
export function gridCellPaint(
  status: GridReviewState,
  community: CommunityStatus | null,
  active: boolean,
  clearFill = false,
): GridCellPaint {
  const paint = basePaint(status, community, active);
  if (!clearFill) return paint;
  return { ...paint, fill: false, fillOpacity: 0 };
}

function basePaint(
  status: GridReviewState,
  community: CommunityStatus | null,
  active: boolean,
): GridCellPaint {
  if (community === "reviewed") {
    return {
      color: BLUE_STROKE,
      weight: 2.5,
      fill: true,
      fillColor: BLUE_FILL,
      fillOpacity: 0.34,
      dashArray: "",
    };
  }
  if (community === "flagged") {
    return {
      color: YELLOW_STROKE,
      weight: 2.5,
      fill: true,
      fillColor: YELLOW_FILL,
      fillOpacity: active ? 0.42 : 0.48,
      dashArray: "8 6",
    };
  }
  if (status === "ai_reviewed") {
    return {
      color: "#c084fc",
      weight: 2,
      fill: !active,
      fillColor: "#a855f7",
      fillOpacity: active ? 0 : 0.16,
      dashArray: "",
    };
  }
  if (status === "complete") {
    return {
      color: "#86efac",
      weight: 1.5,
      fill: true,
      fillColor: "#bbf7d0",
      fillOpacity: 0.22,
      dashArray: "",
    };
  }
  if (active) {
    return {
      color: "#86efac",
      weight: 1.5,
      fill: false,
      fillColor: YELLOW_FILL,
      fillOpacity: 0,
      dashArray: "",
    };
  }
  return {
    color: YELLOW_STROKE,
    weight: 2,
    fill: true,
    fillColor: YELLOW_FILL,
    fillOpacity: 0.14,
    dashArray: "",
  };
}
