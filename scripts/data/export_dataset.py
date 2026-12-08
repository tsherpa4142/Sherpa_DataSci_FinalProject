"""Export matching PostGIS footprints as GeoJSON, GeoPackage and File Geodatabase.

The default selects confirmed detections and writes files under exports/."""
import argparse
from datetime import UTC, datetime
from pathlib import Path

import geopandas as gpd
from shapely.geometry import shape

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from load_settings import ROOT
import config
import db
from export_confirmed import build_confirmed_gdb_zip
from scan_store import query_detections
from review_api import _confirmed_export_records


def main():
    """Query one review status and write dated files in the three supported GIS formats."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", choices=["all", "confirmed", "pending", "rejected"], default="confirmed")
    parser.add_argument("--output", type=Path, default=ROOT / "exports")
    args = parser.parse_args()
    with db.connect() as conn:
        rows = query_detections(conn, None if args.status == "all" else args.status, None)
    if not rows:
        raise SystemExit("No footprints match the requested status.")
    records, geometries = _confirmed_export_records(rows)
    args.output.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    stem = args.output / f"ann_arbor_{args.status}_{stamp}"
    wgs = gpd.GeoDataFrame(records, geometry=geometries, crs=config.WGS84)
    wgs.to_file(stem.with_suffix(".geojson"), driver="GeoJSON")
    wgs.to_crs(config.METRIC_CRS).to_file(stem.with_suffix(".gpkg"), driver="GPKG", layer="footprints")
    source_zip, _, _ = build_confirmed_gdb_zip(records, geometries)
    stem.with_suffix(".gdb.zip").write_bytes(source_zip)
    print(f"Exported {len(rows):,} footprints to {stem}.*")


if __name__ == "__main__":
    main()
