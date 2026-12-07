"""The review queue loads centroids, not polygons."""
from fastapi.testclient import TestClient

from helpers import insert_detection, square_poly


def test_detection_summary_omits_geometry(con):
    import review_api
    import scan_store

    det_id = insert_detection(
        con, geom=square_poly(-83.75, 42.24), status="pending", confidence=0.42, model="sam3"
    )
    rows = scan_store.query_detection_summaries(con, "pending")
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == det_id
    assert row["model"] == "sam3"
    assert row["confidence"] == 0.42
    assert "geometry" not in row
    assert set(row) == {"id", "lng", "lat", "model", "confidence", "area_m2", "revision"}

    client = TestClient(review_api.app)
    res = client.get("/api/detections/summary?status=pending")
    assert res.status_code == 200
    body = res.json()
    assert body["count"] == 1
    assert "geometry" not in body["rows"][0]
    assert "ST_AsGeoJSON" not in res.text
