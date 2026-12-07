"""Tests for Grid Review Mode API (section complete / next / summary)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_db, monkeypatch):
    import review_api

    # Tiny 2-cell land grid — no city boundary / progress dependency.
    fake = [
        ("r0c0", (-83.75, 42.24, -83.74, 42.25)),
        ("r0c1", (-83.74, 42.24, -83.73, 42.25)),
    ]
    monkeypatch.setattr(review_api, "_grid_land_cells", lambda: fake)
    return TestClient(review_api.app)


def test_summary_starts_all_pending(client):
    res = client.get("/api/grid-review/summary")
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    assert body["complete"] == 0
    assert body["pending"] == 2
    assert body["done"] is False
    assert body["active_id"] == "r0c0"


def test_next_and_complete_advances(client):
    nxt = client.get("/api/grid-review/next").json()
    assert nxt["done"] is False
    assert nxt["next_id"] == "r0c0"
    assert nxt["next_bbox"]["west"] == -83.75

    done = client.post("/api/grid-review/sections/r0c0/complete").json()
    assert done["status"] == "complete"
    assert done["cell_id"] == "r0c0"
    assert done["next_id"] == "r0c1"
    assert done["done"] is False

    done2 = client.post("/api/grid-review/sections/r0c1/complete").json()
    assert done2["done"] is True
    assert done2["next_id"] is None

    summary = client.get("/api/grid-review/summary").json()
    assert summary["complete"] == 2
    assert summary["pending"] == 0
    assert summary["done"] is True

    nxt2 = client.get("/api/grid-review/next").json()
    assert nxt2["done"] is True


def test_sections_geojson_status(client):
    client.post("/api/grid-review/sections/r0c0/complete")
    res = client.get("/api/grid-review/sections")
    assert res.status_code == 200
    fc = res.json()
    assert fc["type"] == "FeatureCollection"
    assert fc["count"] == 2
    by_id = {f["properties"]["id"]: f["properties"]["status"] for f in fc["features"]}
    assert by_id["r0c0"] == "complete"
    assert by_id["r0c1"] == "pending"


def test_complete_unknown_cell_404(client):
    res = client.post("/api/grid-review/sections/r99c99/complete")
    assert res.status_code == 404


def test_next_uses_numeric_row_col_order(client, monkeypatch):
    """r2 must come before r10 — lexicographic cell_id sort would reverse that."""
    import review_api

    fake = [
        ("r10c0", (-83.73, 42.24, -83.743, 42.25)),
        ("r2c0", (-83.75, 42.24, -83.74, 42.25)),
        ("r2c1", (-83.74, 42.24, -83.73, 42.25)),
    ]
    monkeypatch.setattr(review_api, "_grid_land_cells", lambda: fake)
    nxt = client.get("/api/grid-review/next").json()
    assert nxt["next_id"] == "r2c0"
    client.post("/api/grid-review/sections/r2c0/complete")
    nxt2 = client.get("/api/grid-review/next").json()
    assert nxt2["next_id"] == "r2c1"
    client.post("/api/grid-review/sections/r2c1/complete")
    nxt3 = client.get("/api/grid-review/next").json()
    assert nxt3["next_id"] == "r10c0"


def test_reopen_undoes_complete(client):
    client.post("/api/grid-review/sections/r0c0/complete")
    assert client.get("/api/grid-review/summary").json()["complete"] == 1

    reopen = client.post("/api/grid-review/sections/r0c0/pending").json()
    assert reopen["status"] == "pending"
    assert reopen["cell_id"] == "r0c0"
    assert reopen["done"] is False
    assert reopen["next_id"] == "r0c0"

    summary = client.get("/api/grid-review/summary").json()
    assert summary["complete"] == 0
    assert summary["pending"] == 2
    assert summary["done"] is False

    by_id = {
        f["properties"]["id"]: f["properties"]["status"]
        for f in client.get("/api/grid-review/sections").json()["features"]
    }
    assert by_id["r0c0"] == "pending"


def test_scanned_scope_limits_queue(client, monkeypatch):
    """scope=scanned walks only the batch-done cells, then reports done."""
    import review_api

    land = [
        ("r0c0", (-83.75, 42.24, -83.74, 42.25)),
        ("r0c1", (-83.74, 42.24, -83.73, 42.25)),
    ]
    monkeypatch.setattr(review_api, "_grid_land_cells", lambda: land)
    monkeypatch.setattr(review_api, "_batch_scanned_cells", lambda: [land[0]])

    summary = client.get("/api/grid-review/summary?scope=scanned").json()
    assert summary["total"] == 1
    assert summary["pending"] == 1
    assert summary["active_id"] == "r0c0"

    sections = client.get("/api/grid-review/sections?scope=scanned").json()
    assert sections["count"] == 1
    assert sections["features"][0]["properties"]["id"] == "r0c0"

    nxt = client.get("/api/grid-review/next?scope=scanned").json()
    assert nxt["next_id"] == "r0c0"

    done = client.post("/api/grid-review/sections/r0c0/complete?scope=scanned").json()
    assert done["done"] is True
    assert done["next_id"] is None

    missing = client.post("/api/grid-review/sections/r0c1/complete?scope=scanned")
    assert missing.status_code == 404


def test_scanned_scope_falls_back_when_batch_file_empty(client, monkeypatch):
    """No done-GeoJSON → cells that currently have confirmed buildings."""
    import review_api

    land = [
        ("r0c0", (-83.75, 42.24, -83.74, 42.25)),
        ("r0c1", (-83.74, 42.24, -83.73, 42.25)),
    ]
    monkeypatch.setattr(review_api, "_grid_land_cells", lambda: land)
    monkeypatch.setattr(review_api, "_batch_scanned_cells", lambda: [])
    monkeypatch.setattr(
        review_api,
        "_cells_with_confirmed_buildings",
        lambda: [land[1]],
    )
    summary = client.get("/api/grid-review/summary?scope=scanned").json()
    assert summary["total"] == 1
    assert summary["active_id"] == "r0c1"


def test_with_buildings_counts_confirmed(client, tmp_db):
    """Cells with confirmed centroids appear in /with-buildings."""
    import json
    import scan_store

    import db

    con = scan_store.connect()
    # Place one confirmed building inside r0c0 bbox (inside the sample grid)
    geom = {
        "type": "Polygon",
        "coordinates": [
            [
                [-83.745, 42.242],
                [-83.744, 42.242],
                [-83.744, 42.243],
                [-83.745, 42.243],
                [-83.745, 42.242],
            ]
        ],
    }
    con.execute(
        f"INSERT INTO detection(geom, lng, lat, model, confidence, area_m2,"
        f" compactness, review_status)"
        f" VALUES ({db.GEOM_WRITE}, %s, %s, 'test', 0.9, 40, 0.7, 'confirmed')",
        (json.dumps(geom), -83.7445, 42.2425),
    )
    con.commit()
    con.close()

    # Bust any module cache from other tests (cache key includes confirmed count).
    import review_api

    review_api._grid_with_buildings_cache = {}
    res = client.get("/api/grid-review/with-buildings?min_count=1")
    assert res.status_code == 200
    body = res.json()
    assert body["count"] == 1
    assert body["features"][0]["properties"]["id"] == "r0c0"
    assert body["features"][0]["properties"]["confirmed_count"] == 1


def test_with_buildings_cache_invalidates_on_set_change(client, tmp_db):
    """Confirm+reject at stable COUNT(*) must not serve a stale cell set."""
    import json

    import db
    import review_api
    import scan_store

    def _insert(lng: float, lat: float, status: str) -> int:
        geom = {
            "type": "Polygon",
            "coordinates": [
                [
                    [lng - 0.0005, lat - 0.0005],
                    [lng + 0.0005, lat - 0.0005],
                    [lng + 0.0005, lat + 0.0005],
                    [lng - 0.0005, lat + 0.0005],
                    [lng - 0.0005, lat - 0.0005],
                ]
            ],
        }
        con = scan_store.connect()
        row = con.execute(
            f"INSERT INTO detection(geom, lng, lat, model, confidence, area_m2,"
            f" compactness, review_status)"
            f" VALUES ({db.GEOM_WRITE}, %s, %s, 'test', 0.9, 40, 0.7, %s)"
            f" RETURNING id",
            (json.dumps(geom), lng, lat, status),
        ).fetchone()
        con.commit()
        det_id = int(row["id"])
        con.close()
        return det_id

    review_api._grid_with_buildings_cache = {}
    # Building in r0c0
    first = _insert(-83.7445, 42.2425, "confirmed")
    body1 = client.get("/api/grid-review/with-buildings?min_count=1").json()
    assert body1["count"] == 1
    assert body1["features"][0]["properties"]["id"] == "r0c0"

    # Reject first, confirm one in r0c1 — COUNT(*) stays 1 but cells must change.
    con = scan_store.connect()
    con.execute(
        "UPDATE detection SET review_status='rejected' WHERE id=%s", (first,)
    )
    con.commit()
    con.close()
    _insert(-83.7345, 42.2425, "confirmed")

    body2 = client.get("/api/grid-review/with-buildings?min_count=1").json()
    assert body2["count"] == 1
    assert body2["features"][0]["properties"]["id"] == "r0c1"


def test_ai_review_persists_then_human_approves_and_reopens(client):
    marked = client.post("/api/grid-review/sections/r0c0/ai-reviewed")
    assert marked.status_code == 200
    assert marked.json()["reviewer"] == "codex"
    summary = client.get("/api/grid-review/summary").json()
    assert (summary["complete"], summary["ai_reviewed"], summary["pending"]) == (1, 1, 1)
    assert client.get("/api/grid-review/next").json()["next_id"] == "r0c1"
    assert client.get("/api/grid-review/statuses").json()["cells"]["r0c0"]["reviewer"] == "codex"
    props = client.get("/api/grid-review/sections").json()["features"][0]["properties"]
    assert props["status"] == "complete" and props["reviewer"] == "codex"
    approved = client.post("/api/grid-review/sections/r0c0/complete", headers={"X-Reviewer": "Sherpa"})
    assert approved.json()["reviewer"] == "Sherpa"
    # Human names stay on the write the reviewer just made, and off the public read.
    assert client.get("/api/grid-review/statuses").json()["cells"]["r0c0"]["reviewer"] is None
    summary = client.get("/api/grid-review/summary").json()
    assert (summary["complete"], summary["ai_reviewed"], summary["pending"]) == (1, 0, 1)
    client.post("/api/grid-review/sections/r0c0/pending")
    assert client.get("/api/grid-review/statuses").json()["cells"] == {}
    assert client.get("/api/grid-review/summary").json()["pending"] == 2


def test_ai_review_rejects_unknown_cells(client):
    assert client.post("/api/grid-review/sections/missing/ai-reviewed").status_code == 404


def test_community_review_is_separate_from_completion(client):
    """A community mark is its own row: names stay off public reads, and Remove mark keeps it."""
    import scan_store

    assert client.post("/api/grid-review/sections/r99c99/community-flag").status_code == 404
    assert client.post("/api/grid-review/sections/r99c99/community-reviewed").status_code == 404
    assert client.post("/api/grid-review/sections/r99c99/community-clear").status_code == 404

    before = client.get("/api/sync-state").json()["grid"]
    flagged = client.post(
        "/api/grid-review/sections/r0c0/community-flag",
        headers={"X-Reviewer": "Sherpa"},
    )
    assert flagged.status_code == 200
    assert flagged.json() == {"cell_id": "r0c0", "community_status": "flagged"}
    assert "flagged_by" not in flagged.json()
    assert client.get("/api/sync-state").json()["grid"] != before

    summary = client.get("/api/grid-review/summary").json()
    assert summary["community_flagged"] == 1
    assert summary["community_reviewed"] == 0
    assert summary["complete"] == 0

    props = {
        f["properties"]["id"]: f["properties"]
        for f in client.get("/api/grid-review/sections").json()["features"]
    }
    assert props["r0c0"]["status"] == "pending"
    assert props["r0c0"]["community_status"] == "flagged"
    assert props["r0c1"]["community_status"] is None
    assert "flagged_by" not in props["r0c0"]

    cells = client.get("/api/grid-review/statuses").json()["cells"]
    assert cells["r0c0"]["status"] == "pending"
    assert cells["r0c0"]["community_status"] == "flagged"
    assert "flagged_by" not in cells["r0c0"]

    con = scan_store.connect()
    stored = con.execute(
        "SELECT flagged_by, status FROM grid_community_review WHERE cell_id = %s",
        ("r0c0",),
    ).fetchone()
    con.close()
    assert stored["flagged_by"] == "Sherpa"
    assert stored["status"] == "flagged"

    reviewed = client.post(
        "/api/grid-review/sections/r0c1/community-reviewed",
        headers={"X-Reviewer": "neighbor"},
    )
    assert reviewed.json()["community_status"] == "reviewed"
    summary = client.get("/api/grid-review/summary").json()
    assert (summary["community_flagged"], summary["community_reviewed"]) == (1, 1)

    again = client.post("/api/grid-review/sections/r0c1/community-flag")
    assert again.json()["community_status"] == "flagged"
    con = scan_store.connect()
    row = con.execute(
        "SELECT status, reviewed_by, reviewed_at FROM grid_community_review WHERE cell_id = %s",
        ("r0c1",),
    ).fetchone()
    con.close()
    assert row["status"] == "flagged"
    assert row["reviewed_by"] is None
    assert row["reviewed_at"] is None

    client.post("/api/grid-review/sections/r0c1/community-reviewed")
    client.post("/api/grid-review/sections/r0c1/complete")
    client.post("/api/grid-review/sections/r0c1/pending")
    cells = client.get("/api/grid-review/statuses").json()["cells"]
    assert cells["r0c1"]["status"] == "pending"
    assert cells["r0c1"]["community_status"] == "reviewed"
    assert client.get("/api/grid-review/summary").json()["complete"] == 0

    cleared = client.post("/api/grid-review/sections/r0c0/community-clear")
    assert cleared.json()["community_status"] is None
    cells = client.get("/api/grid-review/statuses").json()["cells"]
    assert "r0c0" not in cells
    assert cells["r0c1"]["community_status"] == "reviewed"


def test_community_flag_respects_scanned_scope(client, monkeypatch):
    import review_api

    land = [
        ("r0c0", (-83.75, 42.24, -83.74, 42.25)),
        ("r0c1", (-83.74, 42.24, -83.73, 42.25)),
    ]
    monkeypatch.setattr(review_api, "_grid_land_cells", lambda: land)
    monkeypatch.setattr(review_api, "_batch_scanned_cells", lambda: [land[0]])
    assert client.post("/api/grid-review/sections/r0c1/community-flag?scope=scanned").status_code == 404
    ok = client.post("/api/grid-review/sections/r0c0/community-reviewed?scope=scanned")
    assert ok.status_code == 200
    assert ok.json()["community_status"] == "reviewed"
