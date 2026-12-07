/** Checks that a multi-part footprint is hit-tested per part. */
import { describe, expect, it } from "vitest";
import { polygonIntersectsCircle } from "./circleSelect";

describe("polygonIntersectsCircle", () => {
  it("hits a wide part from its own middle when another part is far away", () => {
    const geom = {
      type: "MultiPolygon" as const,
      coordinates: [
        [[[0, 0], [0.01, 0], [0.01, 0.01], [0, 0.01], [0, 0]]],
        [[[10, 0], [20, 0], [20, 0.2], [10, 0.2], [10, 0]]],
      ],
    };
    // Just south of the wide part. 15 km covers that part's vertex average
    // (~14°E, 0.08°N) and misses both the corners and the distant first part.
    expect(polygonIntersectsCircle(geom, -0.02, 14, 15_000)).toBe(true);
  });

  it("does not select the empty gap between two parts", () => {
    const geom = {
      type: "MultiPolygon" as const,
      coordinates: [
        [[[-83.8, 42.28], [-83.799, 42.28], [-83.799, 42.281], [-83.8, 42.281], [-83.8, 42.28]]],
        [[[-83.7, 42.28], [-83.699, 42.28], [-83.699, 42.281], [-83.7, 42.281], [-83.7, 42.28]]],
      ],
    };
    expect(polygonIntersectsCircle(geom, 42.2805, -83.75, 30)).toBe(false);
    expect(polygonIntersectsCircle(geom, 42.2805, -83.7995, 30)).toBe(true);
  });
});
