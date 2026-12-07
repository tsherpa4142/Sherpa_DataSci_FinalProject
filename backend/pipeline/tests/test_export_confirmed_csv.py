"""Tests for GET /api/detections/export/confirmed.csv."""
from __future__ import annotations

import csv
import io

import pytest
from fastapi.testclient import TestClient

from helpers import insert_detection, square_poly


@pytest.fixture()
def client(tmp_db):
    import review_api

    return TestClient(review_api.app)


def test_confirmed_csv_404_when_empty(client):
    res = client.get("/api/detections/export/confirmed.csv")
    assert res.status_code == 404


def test_confirmed_csv_headers_and_rows(client, con):
    geom_a = square_poly(-83.75, 42.24)
    geom_b = square_poly(-83.76, 42.25)
    id_a = insert_detection(con, geom=geom_a, status="confirmed", confidence=0.91, model="sam3")
    id_b = insert_detection(con, geom=geom_b, status="confirmed", confidence=0.82, model="sam3")

    res = client.get("/api/detections/export/confirmed.csv")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/csv")

    rows = list(csv.DictReader(io.StringIO(res.text)))
    assert len(rows) == 2
    assert list(rows[0].keys()) == [
        "OBJECTID",
        "det_id",
        "model",
        "confidence",
        "area_m2",
        "compactness",
        "scan_id",
        "lng",
        "lat",
    ]
    det_ids = {int(r["det_id"]) for r in rows}
    assert det_ids == {id_a, id_b}
    assert rows[0]["OBJECTID"] == "1"
    assert rows[1]["OBJECTID"] == "2"
