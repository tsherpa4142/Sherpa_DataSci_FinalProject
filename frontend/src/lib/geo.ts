/** Convert scan distances to coordinate offsets for the map preview. */

/** Meters per degree of latitude (spherical approximation). */
export const METERS_PER_DEGREE_LAT = 111320;

/**
 * Degree deltas for a given distance in meters at a latitude.
 *
 * Longitude degrees shrink by cos(latitude), so a square drawn in degrees stays
 * square on the ground.
 */
export function metersToDegrees(
  lat: number,
  meters: number
): { dLat: number; dLng: number } {
  return {
    dLat: meters / METERS_PER_DEGREE_LAT,
    dLng: meters / (METERS_PER_DEGREE_LAT * Math.cos((lat * Math.PI) / 180)),
  };
}

/**
 * Convert a square scan area into the bounding box the backend expects.
 *
 * @param center - Center as [latitude, longitude] in degrees.
 * @param radiusM - Half-width of the square in meters (center to edge).
 * @returns `[west, south, east, north]` for GeoJSON/API use.
 */
export function circleBbox(
  center: [number, number],
  radiusM: number
): [number, number, number, number] {
  const [lat, lng] = center;
  const { dLat, dLng } = metersToDegrees(lat, radiusM);
  return [lng - dLng, lat - dLat, lng + dLng, lat + dLat];
}
