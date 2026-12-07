import { describe, expect, it } from "vitest";
import { LAYER_VIEWPORT_LIMIT, layerFetchPlan, padViewport, viewportInside } from "./layerScope";

const view: [number, number, number, number] = [-83.9, 42.15, -83.7, 42.35];

describe("layerFetchPlan", () => {
  it("loads a small layer whole", () => {
    expect(layerFetchPlan(LAYER_VIEWPORT_LIMIT, view)).toEqual({ mode: "all" });
    expect(layerFetchPlan(0, null)).toEqual({ mode: "all" });
  });

  it("waits for the map when the layer is large and bounds are unknown", () => {
    expect(layerFetchPlan(LAYER_VIEWPORT_LIMIT + 1, null)).toEqual({ mode: "wait" });
    expect(layerFetchPlan(null, null)).toEqual({ mode: "wait" });
  });

  it("clips a large layer to a padded viewport", () => {
    const plan = layerFetchPlan(LAYER_VIEWPORT_LIMIT + 1, view);
    expect(plan.mode).toBe("bbox");
    if (plan.mode !== "bbox") return;
    expect(plan.bbox).toEqual(padViewport(view));
    expect(viewportInside(plan.bbox, view)).toBe(true);
    expect(viewportInside(null, view)).toBe(false);
  });
});
