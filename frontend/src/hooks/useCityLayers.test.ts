import type { FeatureCollection, MultiPolygon, Polygon, Position } from "geojson";
import { expect, it } from "vitest";
import { cityOutline, sharedGridLines } from "./useCityLayers";

it("uses only the exterior ring of the largest city polygon", () => {
  const detached: Position[] = [[6, 0], [7, 0], [7, 1], [6, 1], [6, 0]];
  const exterior: Position[] = [[0, 0], [5, 0], [5, 5], [0, 5], [0, 0]];
  const hole: Position[] = [[3, 1], [1, 1], [1, 3], [3, 3], [3, 1]];
  const boundary: FeatureCollection<MultiPolygon> = {
    type: "FeatureCollection",
    features: [{
      type: "Feature",
      properties: {},
      geometry: { type: "MultiPolygon", coordinates: [[detached], [exterior, hole]] },
    }],
  };

  expect(cityOutline(boundary)?.geometry).toEqual({ type: "LineString", coordinates: exterior });
});

it("draws shared grid edges without tracing the city limits or interior holes", () => {
  const left: Position[] = [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]];
  const hole: Position[] = [[0.2, 0.2], [0.2, 0.4], [0.4, 0.4], [0.4, 0.2], [0.2, 0.2]];
  const right: Position[] = [[1, 0], [2, 0], [2, 1], [1, 1], [1, 0]];
  const grid: FeatureCollection<Polygon> = {
    type: "FeatureCollection",
    features: [[left, hole], [right]].map((coordinates) => ({
      type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates },
    })),
  };

  expect(sharedGridLines(grid)).toEqual({ type: "MultiLineString", coordinates: [[[1, 1], [1, 0]]] });
});
