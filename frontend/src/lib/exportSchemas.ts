/** Field definitions for the database preview and downloadable schema tables. */

export interface SchemaField {
  field: string;
  type: string;
  description: string;
}

export const CONFIRMED_BUILDINGS_SCHEMA: SchemaField[] = [
  { field: "OBJECTID", type: "integer", description: "1-based row index in export" },
  { field: "det_id", type: "integer", description: "Global detection.id primary key" },
  { field: "model", type: "string", description: "Detection engine (e.g. sam3)" },
  { field: "confidence", type: "float", description: "Model confidence score (nullable)" },
  { field: "area_m2", type: "float", description: "Footprint area in square meters (nullable)" },
  { field: "compactness", type: "float", description: "Polsby-Popper compactness (nullable)" },
  { field: "scan_id", type: "integer", description: "FK to scanned_area.id (nullable)" },
  { field: "lng", type: "float", description: "Centroid longitude (WGS84)" },
  { field: "lat", type: "float", description: "Centroid latitude (WGS84)" },
  {
    field: "geometry",
    type: "GeoJSON / SHAPE",
    description:
      "Polygon footprints — WGS 84 in GeoJSON. GeoPackage and File Geodatabase use UTM zone 17N. The geodatabase geometry is MultiPolygon.",
  },
];

export const HOUSEHOLDS_SCHEMA: SchemaField[] = [
  {
    field: "house id",
    type: "integer",
    description:
      "Sampling number. Neighbors are not numbered in geographic order. The same building keeps this number across rebuilds. The GeoJSON property household_id is the same value.",
  },
  {
    field: "Strata",
    type: "string",
    description: "reference or outside_reference. The GeoJSON property stratum_id is the same value.",
  },
  {
    field: "Latitude",
    type: "string",
    description: "Centroid latitude as text with six decimal places, for navigation.",
  },
  {
    field: "Longitude",
    type: "string",
    description: "Centroid longitude as text with six decimal places, for navigation.",
  },
  {
    field: "additional community review",
    type: "string",
    description:
      "yes when the building centroid is inside a light-blue community-reviewed cell; otherwise no. A yellow cell that still needs community review is no.",
  },
  {
    field: "frame_key",
    type: "string",
    description: "Stable footprint identity used across sampling-frame rebuilds.",
  },
  {
    field: "source",
    type: "string",
    description: "Identifies a confirmed detection, reviewed candidate, or optional reference outline.",
  },
  {
    field: "detection_id",
    type: "integer",
    description: "GeoJSON only. FK to detection.id when source is confirmed_detection (nullable)",
  },
  {
    field: "geometry",
    type: "GeoJSON",
    description: "Footprint polygon in WGS84 (GeoJSON endpoint only)",
  },
];

export interface PullEndpoint {
  path: string;
  description: string;
}

export const PULL_ENDPOINTS: PullEndpoint[] = [
  { path: "/api/detections?status=confirmed", description: "Live confirmed buildings as GeoJSON (PostGIS)" },
  {
    path: "/api/detections/export/confirmed.gdb.zip",
    description: "Confirmed buildings File Geodatabase (For ArcGIS), zipped",
  },
  { path: "/api/detections/export/confirmed.gpkg", description: "Confirmed buildings GeoPackage" },
  {
    path: "/api/detections/export/confirmed?format=gdb|gpkg|geojson|csv",
    description: "Same exports via ?format= (gdb = File Geodatabase for ArcGIS)",
  },
  { path: "/api/detections/export/confirmed.csv", description: "Confirmed buildings CSV (no geometry)" },
  { path: "/api/households", description: "Household sampling frame as GeoJSON" },
  { path: "/api/households.csv", description: "Household sampling frame as CSV" },
  { path: "/api/detection-stats", description: "Pending/confirmed/rejected counts + coverage %" },
  {
    path: "/api/frame-stats",
    description: "Household counts by stratum, drift vs confirmed, last rebuild",
  },
  { path: "/api/frame/drift", description: "Detail rows from v_frame_drift (missing / stale)" },
  { path: "/api/detection-events", description: "Recent detection_event audit feed" },
  { path: "/api/detections/{id}/history", description: "Audit trail for one detection" },
  { path: "/api/coverage", description: "Union of scanned areas + percent scanned" },
  { path: "/api/coverage/remaining", description: "City boundary minus scanned areas" },
  { path: "/api/candidates", description: "Legacy batch-pipeline candidates with review status" },
];

/** Serialize schema fields to a downloadable CSV string. */
export function schemaToCsv(schema: SchemaField[]): string {
  const lines = ["field,type,description"];
  for (const row of schema) {
    const desc = row.description.replace(/"/g, '""');
    lines.push(`${row.field},${row.type},"${desc}"`);
  }
  return lines.join("\n");
}

/** Trigger a browser download of a text blob. */
export function downloadTextFile(filename: string, content: string, mime = "text/csv"): void {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}
