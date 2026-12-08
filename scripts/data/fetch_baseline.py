"""Download Microsoft US footprints for Michigan and clip to Ann Arbor (Python CLI).

Loads polygons into PostGIS ``baseline_footprint`` for QA layers (gaps / missing).
Run: ``.venv/bin/python scripts/data/fetch_baseline.py --load``
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

import requests
from shapely import make_valid, normalize
from shapely.geometry import MultiPolygon, mapping, shape
from shapely.prepared import prep

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from load_settings import ROOT
import city_geometry as geo
import config
import db

MAX_DOWNLOAD = 500_000_000


def download(path):
    """Check the archive size before replacing the cached download."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with requests.get(config.MICROSOFT_BASELINE_URL, stream=True, timeout=60) as response:
        response.raise_for_status()
        announced = int(response.headers.get("Content-Length") or 0)
        if announced <= 0 or announced > MAX_DOWNLOAD:
            raise ValueError("Download size is unknown or exceeds 500 MB. Obtain approval before proceeding.")
        staged = path.with_suffix(".partial")
        with staged.open("wb") as output:
            for block in response.iter_content(1024 * 1024):
                if output.tell() + len(block) > MAX_DOWNLOAD:
                    raise ValueError("Microsoft archive exceeded the 500 MB download limit.")
                output.write(block)
        if staged.stat().st_size != announced:
            raise ValueError("Incomplete Microsoft archive.")
        staged.replace(path)


def clip(archive, city):
    """Stream candidate features and yield unique polygons clipped to the city."""
    extent = city.bounds
    prepared = prep(city)
    seen = set()
    with ZipFile(archive) as source, source.open("Michigan.geojson") as stream:
        for line in stream:
            text = line.strip().rstrip(b",")
            if not text.startswith(b'{"type":"Feature",'):
                continue
            row = json.loads(text)
            original = shape(row["geometry"])
            minx, miny, maxx, maxy = original.bounds
            if maxx < extent[0] or maxy < extent[1] or minx > extent[2] or miny > extent[3]:
                continue
            geom = make_valid(original)
            if not prepared.intersects(geom):
                continue
            parts = geo.polygons(geom.intersection(city))
            if not parts:
                continue
            polygon = normalize(MultiPolygon(parts))
            identifier = sha256(polygon.wkb).hexdigest()
            if identifier in seen:
                continue
            seen.add(identifier)
            yield {"type": "Feature", "geometry": mapping(polygon), "properties": {"id": identifier, **row["properties"]}}


def upload(features):
    """Insert new reference footprints without duplicating previously loaded IDs."""
    with db.connect() as conn, conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO baseline_footprint (footprint_id, source, geom) "
            "VALUES (%s, %s, ST_Multi(ST_GeomFromGeoJSON(%s))) ON CONFLICT (footprint_id) DO NOTHING",
            [(f["properties"]["id"], "Microsoft US Building Footprints v2", json.dumps(f["geometry"])) for f in features],
        )


def main():
    """Prepare the optional reference layer and load it into PostGIS when requested."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ROOT / ".runtime" / "michigan-buildings.zip")
    parser.add_argument("--output", type=Path, default=config.REFERENCE_DIR / "ms_footprints.geojson")
    parser.add_argument("--load", action="store_true", help="Insert clipped footprints into the dedicated project")
    args = parser.parse_args()
    if not args.archive.is_file():
        download(args.archive)
    city = geo.boundary()
    features = list(clip(args.archive, city))
    if len(features) < 1000:
        raise RuntimeError(f"Unexpectedly few Ann Arbor baseline features: {len(features)}.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"type": "FeatureCollection", "features": features}, separators=(",", ":")))
    if args.load:
        upload(features)
    print(f"Prepared {len(features):,} clipped Microsoft footprints" + (" and loaded them into PostGIS." if args.load else "."))


if __name__ == "__main__":
    main()
