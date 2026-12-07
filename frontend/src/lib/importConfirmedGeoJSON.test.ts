/**
 * Unit tests for client-side import validation.
 *
 * Upload JSON is the one path where a reviewer can overwrite the whole confirmed
 * set from a file, so bad input must be rejected with a readable reason before it
 * reaches the API. These cover the shapes a real user actually drops in: another
 * machine's export, a half-written file, the wrong GeoJSON type.
 *
 * `importConfirmedGeoJSON` itself is not exercised here — it only wraps `fetch`,
 * and these tests deliberately require no backend.
 */

import { describe, expect, it } from "vitest";
import { validateConfirmedExportJson } from "./importConfirmedGeoJSON";

/** A minimal feature matching the Download JSON export shape. */
function feature(id = 1, type: "Polygon" | "MultiPolygon" = "Polygon") {
  return {
    type: "Feature",
    properties: { OBJECTID: id, det_id: id, model: "sam3" },
    geometry: {
      type,
      coordinates:
        type === "Polygon"
          ? [[[-83.7, 42.15], [-83.7, 42.151], [-83.699, 42.151], [-83.7, 42.15]]]
          : [[[[-83.7, 42.15], [-83.7, 42.151], [-83.699, 42.151], [-83.7, 42.15]]]],
    },
  };
}

describe("validateConfirmedExportJson — accepts", () => {
  it("a well-formed export FeatureCollection", () => {
    const fc = { type: "FeatureCollection", features: [feature(1), feature(2)] };
    expect(() => validateConfirmedExportJson(fc)).not.toThrow();
  });

  it("MultiPolygon geometry", () => {
    const fc = { type: "FeatureCollection", features: [feature(1, "MultiPolygon")] };
    expect(() => validateConfirmedExportJson(fc)).not.toThrow();
  });

  it("a large file by spot-checking only the first few features", () => {
    // Validation samples the first 5; a bad feature later is left to the server.
    const features = [...Array(50)].map((_, i) => feature(i + 1));
    features[40] = { type: "Feature", properties: {}, geometry: null } as never;
    const fc = { type: "FeatureCollection", features };
    expect(() => validateConfirmedExportJson(fc)).not.toThrow();
  });
});

describe("validateConfirmedExportJson — rejects", () => {
  it("null and non-objects", () => {
    expect(() => validateConfirmedExportJson(null)).toThrow(/not a JSON object/i);
    expect(() => validateConfirmedExportJson("nope")).toThrow(/not a JSON object/i);
    expect(() => validateConfirmedExportJson(42)).toThrow(/not a JSON object/i);
  });

  it("a GeoJSON object that is not a FeatureCollection", () => {
    expect(() => validateConfirmedExportJson(feature(1))).toThrow(/FeatureCollection/);
  });

  it("a FeatureCollection with a non-array features property", () => {
    expect(() =>
      validateConfirmedExportJson({ type: "FeatureCollection", features: "oops" })
    ).toThrow(/must be an array/i);
  });

  it("an empty FeatureCollection", () => {
    expect(() =>
      validateConfirmedExportJson({ type: "FeatureCollection", features: [] })
    ).toThrow(/no features to import/i);
  });

  it("a feature that is not typed Feature, naming the index", () => {
    const fc = { type: "FeatureCollection", features: [feature(1), { type: "Nope" }] };
    expect(() => validateConfirmedExportJson(fc)).toThrow(/features\[1\]/);
  });

  it("point geometry — footprints must be areas", () => {
    const fc = {
      type: "FeatureCollection",
      features: [{ type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [0, 0] } }],
    };
    expect(() => validateConfirmedExportJson(fc)).toThrow(/Polygon or MultiPolygon/);
  });

  it("a feature with null geometry", () => {
    const fc = {
      type: "FeatureCollection",
      features: [{ type: "Feature", properties: {}, geometry: null }],
    };
    expect(() => validateConfirmedExportJson(fc)).toThrow(/Polygon or MultiPolygon/);
  });
});
