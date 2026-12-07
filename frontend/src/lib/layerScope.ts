/**
 * Decide whether a building layer is small enough to load whole, or only the
 * part of the city currently on screen.
 *
 * The map used to download every footprint before it knew the viewport. Above
 * a few thousand polygons that first response is what makes the page feel stuck.
 */

/** Above this many footprints, fetch the layer for the visible map only. */
export const LAYER_VIEWPORT_LIMIT = 4000;

/** `[west, south, east, north]` in WGS84 degrees. */
export type BBox = [number, number, number, number];

export type LayerPlan =
  | { mode: "all" }
  | { mode: "bbox"; bbox: BBox }
  /** Count is large (or still unknown) and the map has not reported bounds yet. */
  | { mode: "wait" };

/** Expand a viewport so a small pan does not immediately refetch. */
export function padViewport(bbox: BBox, fraction = 0.35): BBox {
  const padX = (bbox[2] - bbox[0]) * fraction;
  const padY = (bbox[3] - bbox[1]) * fraction;
  return [bbox[0] - padX, bbox[1] - padY, bbox[2] + padX, bbox[3] + padY];
}

/**
 * True when `visible` sits inside the padded bbox we last fetched.
 * A null padded bbox means we have not fetched a viewport yet.
 */
export function viewportInside(padded: BBox | null, visible: BBox): boolean {
  if (!padded) return false;
  return (
    padded[0] <= visible[0] &&
    padded[1] <= visible[1] &&
    padded[2] >= visible[2] &&
    padded[3] >= visible[3]
  );
}

/**
 * How to load one status layer.
 *
 * `count === null` means stats have not arrived. Prefer the viewport when we
 * have one, and otherwise wait — never guess that the whole city is small.
 */
export function layerFetchPlan(count: number | null, viewport: BBox | null): LayerPlan {
  if (count != null && count <= LAYER_VIEWPORT_LIMIT) return { mode: "all" };
  if (!viewport) return { mode: "wait" };
  return { mode: "bbox", bbox: padViewport(viewport) };
}
