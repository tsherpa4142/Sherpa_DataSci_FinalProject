/** Test which polygons intersect a circular map selection. */

import type { Feature, Geometry, Position } from "geojson";

/** Great-circle distance in meters between two WGS84 points. */
export function haversineMeters(
  lat1: number,
  lng1: number,
  lat2: number,
  lng2: number
): number {
  const R = 6371000;
  const toRad = (d: number) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLng = toRad(lng2 - lng1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
}

function exteriorRings(geom: Geometry): Position[][] {
  if (geom.type === "Polygon") {
    const ring = geom.coordinates[0];
    return ring ? [ring] : [];
  }
  if (geom.type === "MultiPolygon") {
    return geom.coordinates.flatMap((poly) => (poly[0] ? [poly[0]] : []));
  }
  return [];
}

function pointInRing(lng: number, lat: number, ring: Position[]): boolean {
  if (ring.length < 3) return false;
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const xi = ring[i][0];
    const yi = ring[i][1];
    const xj = ring[j][0];
    const yj = ring[j][1];
    const intersect =
      yi > lat !== yj > lat &&
      lng < ((xj - xi) * (lat - yi)) / (yj - yi + Number.EPSILON) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

/** Ray-cast point-in-polygon for each exterior ring (lng/lat as x/y). */
export function pointInPolygon(lng: number, lat: number, geom: Geometry): boolean {
  return exteriorRings(geom).some((ring) => pointInRing(lng, lat, ring));
}

/**
 * True if the polygon intersects the circle in any way:
 * - any vertex inside the circle
 * - centroid inside the circle
 * - circle center inside the polygon
 */
export function polygonIntersectsCircle(
  geom: Geometry,
  centerLat: number,
  centerLng: number,
  radiusM: number
): boolean {
  if (radiusM <= 0) return false;
  if (pointInPolygon(centerLng, centerLat, geom)) return true;

  for (const coords of exteriorRings(geom)) {
    if (coords.length === 0) continue;
    let sx = 0;
    let sy = 0;
    let n = 0;
    let vertexInside = false;
    for (const [lng, lat] of coords) {
      if (haversineMeters(centerLat, centerLng, lat, lng) <= radiusM) vertexInside = true;
      sx += lng;
      sy += lat;
      n += 1;
    }
    if (vertexInside) return true;
    if (n > 0 && haversineMeters(centerLat, centerLng, sy / n, sx / n) <= radiusM) return true;
  }
  return false;
}

/** Collect detection ids whose geometries intersect the lasso circle. */
export function idsIntersectingCircle(
  features: Feature[],
  centerLat: number,
  centerLng: number,
  radiusM: number
): number[] {
  const ids: number[] = [];
  for (const f of features) {
    if (!f.geometry) continue;
    const id = Number((f.properties as { id?: unknown } | null)?.id);
    if (!id) continue;
    if (polygonIntersectsCircle(f.geometry, centerLat, centerLng, radiusM)) {
      ids.push(id);
    }
  }
  return [...new Set(ids)].sort((a, b) => a - b);
}
