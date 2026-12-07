"""Tests for confirmed-buildings File Geodatabase (.gdb.zip) export."""
from __future__ import annotations

import io
import tempfile
import zipfile
from pathlib import Path

import pyogrio
import pytest
from fastapi.testclient import TestClient
from pyproj import CRS

from helpers import insert_detection, square_poly


@pytest.fixture()
def client(tmp_db):
    import review_api

    return TestClient(review_api.app)


def test_confirmed_gdb_404_when_empty(client):
    res = client.get("/api/detections/export/confirmed.gdb.zip")
    assert res.status_code == 404


def test_confirmed_gdb_zip_round_trip(client, con):
    import export_confirmed as confirmed_export

    if not confirmed_export.openfilegdb_writable():
        pytest.skip("OpenFileGDB write support not available")

    insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed", confidence=0.9)
    insert_detection(con, geom=square_poly(-83.76, 42.25), status="confirmed", confidence=0.8)

    res = client.get("/api/detections/export/confirmed.gdb.zip")
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("application/zip")
    disp = res.headers.get("content-disposition", "")
    assert ".gdb.zip" in disp
    assert "footprints_full_" in disp

    with zipfile.ZipFile(io.BytesIO(res.content)) as zf:
        names = zf.namelist()
        assert any(n.endswith(".gdbtable") for n in names)
        assert any(n.endswith(".spx") for n in names), "expected spatial index (.spx)"
        gdb_roots = {
            n.split("/")[0] for n in names if "/" in n and n.split("/")[0].endswith(".gdb")
        }
        assert len(gdb_roots) == 1
        gdb_folder = next(iter(gdb_roots))

        with tempfile.TemporaryDirectory() as tmp:
            zf.extractall(tmp)
            gdb_path = Path(tmp) / gdb_folder
            # Read back through pyogrio (the same GDAL that wrote it) rather than
            # an ogrinfo binary: requirements.txt never installs the CLI, so a
            # subprocess check here skipped on every clean venv.
            info = pyogrio.read_info(str(gdb_path), layer="confirmed_buildings")

            assert info["geometry_type"] == "MultiPolygon"
            assert info["features"] == 2
            # FID=OBJECTID / GEOMETRY_NAME=SHAPE are what make ArcGIS treat this
            # as a native feature class.
            assert info["fid_column"] == "OBJECTID"
            assert info["geometry_name"] == "SHAPE"

            fields = set(info["fields"])
            for field in ("det_id", "confidence", "area_m2", "lng", "lat"):
                assert field in fields
            assert {"Shape_Area", "Shape_Length"} <= fields

            # det_id is the documented join key, so it must reach ArcGIS as a
            # true integer. Without TARGET_ARCGIS_VERSION GDAL widens 64-bit ints
            # to Float64 and analysts see 1254.0.
            types = dict(zip(info["fields"], info["ogr_types"]))
            assert types["det_id"] == "OFTInteger64", types
            assert types["scan_id"] == "OFTInteger64", types
            # OBJECTID is the OID, not an attribute; if it were demoted to a
            # regular column GDAL would have renamed it OBJECTID_.
            assert "OBJECTID" not in fields
            assert not any(f.startswith("OBJECTID_") for f in fields)

            # Projected CRS (area metric / UTM), not bare geographic WGS84.
            assert CRS.from_user_input(info["crs"]).is_projected

    # Unified format query
    res2 = client.get("/api/detections/export/confirmed?format=gdb")
    assert res2.status_code == 200
    assert res2.headers["content-type"].startswith("application/zip")


def test_gdb_export_hides_internal_errors(client, con, monkeypatch):
    import review_api

    insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")

    def boom(*_args, **_kwargs):
        raise RuntimeError("secret /tmp/internal.gdb failed to open")

    monkeypatch.setattr(review_api.confirmed_export, "build_confirmed_gdb_zip", boom)
    res = client.get("/api/detections/export/confirmed.gdb.zip")
    assert res.status_code == 500
    assert res.json()["detail"] == "File Geodatabase conversion failed."
    assert "secret" not in res.text
    assert "/tmp/internal.gdb" not in res.text


def test_confirmed_format_rejects_unknown(client, con):
    insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    res = client.get("/api/detections/export/confirmed?format=shapefile")
    assert res.status_code == 400
