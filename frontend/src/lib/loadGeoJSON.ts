/** Load static GeoJSON layers for the map. */

import type { FeatureCollection, Geometry, GeoJsonProperties } from "geojson";

/** Empty collection returned when a layer URL is missing or unreachable. */
const EMPTY: FeatureCollection<Geometry, GeoJsonProperties> = {
  type: "FeatureCollection",
  features: [],
};

/**
 * Fetch a GeoJSON layer from a URL (typically under `/data/`).
 *
 * @param url - Absolute or root-relative path to a `.geojson` file.
 * @returns Parsed FeatureCollection, or `EMPTY` if the request fails or is not OK.
 * @sideEffects Network fetch only; never throws.
 */
export async function loadGeoJSON(
  url: string
): Promise<FeatureCollection<Geometry, GeoJsonProperties>> {
  try {
    const res = await fetch(url);
    if (!res.ok) return EMPTY;
    return (await res.json()) as FeatureCollection<Geometry, GeoJsonProperties>;
  } catch {
    return EMPTY;
  }
}
