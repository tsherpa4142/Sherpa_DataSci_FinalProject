import json
from math import isclose

from fastapi.testclient import TestClient
import pytest
from shapely.geometry import Point, box, mapping
from shapely.ops import transform, unary_union

import city_geometry as geo
import city_scan
import config
import review_api


def test_census_geometry_and_metric_cells():
    city = geo.boundary()
    center = Point(-83.7430, 42.2808)
    assert city.covers(center)
    area = transform(geo.TO_METRIC, city).area
    assert 60_000_000 < area < 90_000_000
    cells = list(geo.scan_cells(city, size_m=500))
    assert len(cells) == 365
    assert len({cell[0] for cell in cells}) == len(cells)
    assert {cell[3] for cell in cells} == {500}
    clipped = unary_union([transform(geo.TO_METRIC, row[4]) for row in cells])
    assert isclose(clipped.area, area, rel_tol=1e-6)
    assert clipped.symmetric_difference(transform(geo.TO_METRIC, city)).area < 0.01


def test_minimum_crop_and_pixel_aspect():
    (west, south, east, north), (w, h) = geo.imagery_window((-83.74301, 42.28079, -83.74299, 42.28081))
    assert min(w, h) >= config.MIN_CROP_PX
    lat, lng = (north + south) / 2, (west + east) / 2
    width = geo.GEOD.inv(west, lat, east, lat)[2]
    height = geo.GEOD.inv(lng, south, lng, north)[2]
    assert min(width, height) >= 159.99
    assert (east - west) / (north - south) == pytest.approx(w / h)


@pytest.mark.parametrize("dsn", [
    "postgresql://postgres.other:password@aws-0-us-east-1.pooler.supabase.com:5432/postgres",
    "postgresql://postgres@127.0.0.1:5432/postgres",
])
def test_separate_supabase_validator_rejects_other_targets(monkeypatch, dsn):
    monkeypatch.setattr(config, "SUPABASE_URL", "https://testproject.supabase.co")
    with pytest.raises(RuntimeError, match="same project"):
        config.require_dedicated_project(dsn)
    config.require_dedicated_project("postgresql://postgres.testproject:password@aws-0-us-east-1.pooler.supabase.com:5432/postgres")


def test_scan_lease_and_dedup_review_exports(con, monkeypatch):
    monkeypatch.setattr(config, "SAM3_MODEL_VERSION", "fixture")
    monkeypatch.setattr(config, "GRID_CELL_M", 500)
    assert city_scan.seed() == 365
    x, y = geo.TO_METRIC(-83.7430, 42.2808)
    size = config.GRID_CELL_M
    cell_id = f"{size}m-{int(y // size)}-{int(x // size)}"
    cell = city_scan.claim(cell_id)
    assert cell and city_scan.claim(cell_id) is None
    roof = transform(geo.TO_WGS, box(x - 5, y - 5, x + 5, y + 5))
    feature = {"geometry": mapping(roof), "properties": {"model": "sam3", "confidence": 0.9}}
    result = city_scan.finish(cell, prepared=[feature])
    assert result["counts"]["confirmed"] == 1
    assert city_scan.claim(cell_id) is None
    rescan = city_scan.claim(cell_id, rescan=True)
    assert city_scan.finish(rescan, prepared=[feature])["counts"]["skipped"] == 1
    assert city_scan.progress(con)["scanned"] == 1
    row = con.execute("SELECT id, model_version, review_status FROM detection").fetchone()
    assert row["model_version"] == "fixture" and row["review_status"] == "confirmed"
    client = TestClient(review_api.app)
    assert client.get("/api/city-grid/progress").json()["scanned"] == 1
    assert client.get("/api/city-grid?scanned_only=true").json()["features"][0]["properties"]["status"] == "rescanned"
    assert client.post(f"/api/detections/{row['id']}/confirm").status_code == 200
    assert client.get("/api/detections/export/confirmed?format=geojson").json()["features"]
    assert client.get("/api/detections/export/confirmed.csv").status_code == 200
    gdb = client.get("/api/detections/export/confirmed.gdb.zip")
    assert gdb.status_code == 200 and gdb.content.startswith(b"PK")
    split = client.post(f"/api/detections/{row['id']}/split", json={"line": [
        geo.TO_WGS(x, y - 10), geo.TO_WGS(x, y + 10),
    ]})
    assert split.status_code == 200, split.text
    assert len(split.json()["ids"]) == 2


def test_boundary_failure_releases_the_scan_lease(con, monkeypatch):
    city_scan.seed()
    cell = city_scan.claim()

    def missing_boundary():
        raise ValueError("City boundary missing.")

    monkeypatch.setattr(geo, "boundary", missing_boundary)
    with pytest.raises(ValueError, match="City boundary missing"):
        city_scan.finish(cell)

    state = con.execute(
        "SELECT state, lease, scan_count, last_error FROM scan_grid_cell WHERE cell_id=%s",
        (cell["cell_id"],),
    ).fetchone()
    assert state == {
        "state": "failed",
        "lease": None,
        "scan_count": 0,
        "last_error": "City boundary missing.",
    }


def test_new_grid_preserves_earlier_cell_sizes(con, monkeypatch):
    old_id, x, y, size, geom = next(geo.scan_cells(geo.boundary(), size_m=200))
    con.execute(
        "INSERT INTO scan_grid_cell (cell_id, west_m, south_m, size_m, geom, state, scan_count) "
        "VALUES (%s, %s, %s, %s, ST_Multi(ST_GeomFromGeoJSON(%s)), 'scanned', 1)",
        (old_id, x, y, size, json.dumps(mapping(geom))),
    )
    con.commit()

    monkeypatch.setattr(config, "GRID_CELL_M", 500)
    assert city_scan.seed() == city_scan.seed() == 365
    assert city_scan.claim(old_id, rescan=True) is None
    client = TestClient(review_api.app)
    grid = client.get("/api/city-grid").json()
    assert grid["progress"]["size_m"] == 500
    assert grid["progress"]["scanned"] == 0
    assert len(grid["features"]) == grid["progress"]["total"] == 365
    assert all(cell["properties"]["id"].startswith("500m-") for cell in grid["features"])
    assert client.get("/api/city-grid?scanned_only=true").json()["features"] == []

    assert city_scan.claim()["size_m"] == 500
    assert city_scan.progress(con)["revision"] != grid["progress"]["revision"]
    assert con.execute("SELECT scan_count FROM scan_grid_cell WHERE cell_id = %s", (old_id,)).fetchone()["scan_count"] == 1


def test_consecutive_failures_stop_without_burning_the_rest_of_the_city():
    streak, stop = city_scan.consecutive_failure_streak(0, failed=True)
    assert (streak, stop) == (1, False)
    streak, stop = city_scan.consecutive_failure_streak(streak, failed=True)
    assert stop is False
    streak, stop = city_scan.consecutive_failure_streak(streak, failed=False)
    assert (streak, stop) == (0, False)
    streak = 0
    for _ in range(3):
        streak, stop = city_scan.consecutive_failure_streak(streak, failed=True)
    assert streak == 3 and stop is True


def test_baseline_layer_comes_from_postgis(con):
    client = TestClient(review_api.app)
    assert client.get("/api/baseline").json()["features"] == []
    geom = json.dumps(mapping(box(-83.744, 42.279, -83.743, 42.280)))
    con.execute("INSERT INTO baseline_footprint VALUES (%s,%s,ST_Multi(ST_GeomFromGeoJSON(%s)))",
                ("baseline-fixture", "fixture", geom))
    con.commit()
    assert client.get("/api/baseline").json()["features"][0]["properties"]["id"] == "baseline-fixture"
    assert client.get("/api/qa/baseline-gaps").json()["features"]
    assert not client.get("/api/qa/candidate-missing").json()["features"]
