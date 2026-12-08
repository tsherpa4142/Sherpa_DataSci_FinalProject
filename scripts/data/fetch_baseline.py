"""Clip a local WGS 84 polygon GeoJSON file for optional reference-layer review."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import geopandas as gpd
from shapely import make_valid, normalize
from shapely.geometry import MultiPolygon, mapping
from shapely.prepared import prep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import load_settings  # noqa: F401  # Load repository settings and Python module paths.
import city_geometry as geo
import config
import db


def clip(path, city):
    """Yield unique polygon features clipped to the Ann Arbor boundary."""
    if not path.is_file():
        raise ValueError("Supply a local GeoJSON file.")
    footprints = gpd.read_file(path, columns=[])
    if footprints.crs is None or footprints.crs.to_epsg() != 4326:
        raise ValueError("Use WGS 84 longitude and latitude coordinates.")
    prepared = prep(city)
    seen = set()
    for original in footprints.geometry:
        if original is None or original.is_empty:
            continue
        geometry = make_valid(original)
        if not prepared.intersects(geometry):
            continue
        parts = geo.polygons(geometry.intersection(city))
        if not parts:
            continue
        polygon = normalize(MultiPolygon(parts))
        # Normalization keeps the key stable across ring and part ordering.
        identifier = sha256(polygon.wkb).hexdigest()
        if identifier in seen:
            continue
        seen.add(identifier)
        yield {"type": "Feature", "geometry": mapping(polygon), "properties": {"id": identifier}}


def upload(features, source):
    """Insert clipped geometries into PostGIS without duplicating existing IDs."""
    with db.connect() as conn, conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO baseline_footprint (footprint_id, source, geom) "
            "VALUES (%s, %s, ST_Multi(ST_GeomFromGeoJSON(%s))) ON CONFLICT (footprint_id) DO NOTHING",
            [(f["properties"]["id"], source, json.dumps(f["geometry"])) for f in features],
        )


def main():
    """Prepare the supplied reference file and load it into PostGIS when requested."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Local WGS 84 polygon GeoJSON")
    parser.add_argument("--output", type=Path, default=config.REFERENCE_DIR / config.REFERENCE_FOOTPRINT_FILENAME)
    parser.add_argument("--source", help="Label for the reference layer. Defaults to the input file name.")
    parser.add_argument("--load", action="store_true", help="Also load the clipped footprints into PostGIS")
    args = parser.parse_args()
    if args.input.resolve() == args.output.resolve():
        parser.error("Choose an output path different from the input file.")
    try:
        features = list(clip(args.input, geo.boundary()))
        if not features:
            raise ValueError("The file contains no polygon area inside Ann Arbor.")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    source = args.source or args.input.stem
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output.parent) as staging:
        staged = Path(staging) / args.output.name
        staged.write_text(json.dumps({"type": "FeatureCollection", "features": features}) + "\n")
        if args.load:
            upload(features, source)
        staged.replace(args.output)
    suffix = " and loaded them into PostGIS." if args.load else "."
    print(f"Prepared {len(features):,} clipped reference footprints{suffix}")


if __name__ == "__main__":
    main()
