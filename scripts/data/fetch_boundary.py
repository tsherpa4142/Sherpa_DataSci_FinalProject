"""Download Census TIGER place polygon and write Ann Arbor city boundary GeoJSON (Python CLI).

Used before grid seeding: ``city_geometry.boundary()`` reads the output file.
Run: ``.venv/bin/python scripts/data/fetch_boundary.py``
"""
import argparse
import json
import sys
from pathlib import Path

import geopandas as gpd
import requests
from shapely import make_valid, union_all
from shapely.geometry import mapping

_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SCRIPTS))
from load_settings import ROOT

sys.path.insert(0, str(ROOT / "backend" / "pipeline"))
import config


def main():
    """Extract the Census place polygon by GEOID and write the map boundary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ROOT / ".runtime" / "tiger2025-michigan-places.zip")
    args = parser.parse_args()
    if not args.archive.exists():
        args.archive.parent.mkdir(parents=True, exist_ok=True)
        with requests.get(config.CENSUS_BOUNDARY_URL, stream=True, timeout=60) as response:
            response.raise_for_status()
            with args.archive.open("xb") as output:
                for chunk in response.iter_content(65536):
                    if output.tell() + len(chunk) > 10_000_000:
                        raise ValueError("Unexpected boundary archive size.")
                    output.write(chunk)
    frame = gpd.read_file("zip://" + str(args.archive), columns=["GEOID", "NAME"])
    city = frame.loc[frame["GEOID"] == config.CENSUS_GEOID].to_crs(config.WGS84)
    if len(city) != 1 or city["NAME"].iloc[0] != "Ann Arbor":
        raise ValueError("Expected exactly one Census Ann Arbor city polygon.")
    feature = {"type": "Feature", "properties": {
        "name": "Ann Arbor city", "geoid": config.CENSUS_GEOID,
        "source": config.CENSUS_BOUNDARY_URL,
    }, "geometry": mapping(make_valid(union_all(city.geometry)))}
    config.CITY_BOUNDARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.CITY_BOUNDARY_PATH.write_text(json.dumps({"type": "FeatureCollection", "features": [feature]}, separators=(",", ":")) + "\n")
    print(f"Wrote {config.CITY_BOUNDARY_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
