"""Frame stats / drift / rebuild payload + detection_event feed."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from helpers import insert_detection, square_poly


@pytest.fixture()
def client(tmp_db):
    import review_api

    return TestClient(review_api.app)


def test_frame_stats_includes_drift_and_last_build(con, client):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24))
    scan_store.set_status(con, det_id, "confirmed", actor="alice")

    res = client.get("/api/frame-stats")
    assert res.status_code == 200
    body = res.json()
    assert "by_stratum" in body
    assert "total" in body
    assert "drift" in body
    assert "missing_from_frame" in body["drift"]
    assert "stale_in_frame" in body["drift"]
    assert "last_build" in body
    # Confirmed but not yet in household → missing_from_frame ≥ 1
    assert body["drift"]["missing_from_frame"] >= 1


def test_frame_drift_list(con, client):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.751, 42.241))
    scan_store.set_status(con, det_id, "confirmed")

    res = client.get("/api/frame/drift?limit=50")
    assert res.status_code == 200
    body = res.json()
    assert "items" in body
    assert any(
        i.get("drift") == "missing_from_frame" and i.get("detection_id") == det_id
        for i in body["items"]
    )


def test_household_csv_community_review_follows_the_cell(con, client):
    import json

    import areas
    import db
    import grid_cells as gc

    area = areas.current_area()

    def add_house(house_id, lng, lat):
        con.execute(
            f"INSERT INTO household(household_id, stratum_id, source, frame_key, geom, lng, lat)"
            f" VALUES (%s, 'reference', 'confirmed_detection', %s, {db.GEOM_WRITE}, %s, %s)",
            (house_id, f"det:{house_id}", json.dumps(square_poly(lng, lat)), lng, lat),
        )
        return gc.cell_id_at(
            lng, lat, aoi=area.bbox, cell_m=area.grid_review_cell_m, overlap=area.grid_review_overlap,
        )

    reviewed_cell = add_house(7, -83.75, 42.25)
    flagged_cell = add_house(8, -83.75, 42.29)
    assert reviewed_cell and flagged_cell and reviewed_cell != flagged_cell
    con.execute(
        "INSERT INTO grid_community_review(cell_id, status) VALUES (%s, 'reviewed'), (%s, 'flagged')",
        (reviewed_cell, flagged_cell),
    )
    con.commit()

    res = client.get("/api/households.csv")
    assert res.status_code == 200
    lines = res.text.strip().splitlines()
    assert lines[0] == (
        "house id,Strata,Latitude,Longitude,additional community review,frame_key,source"
    )
    rows = {line.split(",")[0]: line for line in lines[1:]}
    assert ",yes," in rows["7"]
    assert rows["7"].split(",")[1:4] == ["reference", "42.250000", "-83.750000"]
    assert ",no," in rows["8"]


def test_detection_events_feed_and_actor_header(con, client):
    det_id = insert_detection(con, geom=square_poly(-83.752, 42.242))

    res = client.post(
        f"/api/detections/{det_id}/confirm",
        headers={"X-Reviewer": "bob"},
    )
    assert res.status_code == 200

    hist = client.get(f"/api/detections/{det_id}/history")
    assert hist.status_code == 200
    events = hist.json()["events"]
    assert events[-1]["action"] == "confirm"
    assert events[-1]["actor"] == "bob"

    feed = client.get("/api/detection-events?limit=20")
    assert feed.status_code == 200
    assert any(
        e.get("detection_id") == det_id and e.get("actor") == "bob"
        for e in feed.json()["events"]
    )


def test_manual_detection_records_the_reviewer(con, client):
    """A painted footprint is a human edit — X-Reviewer must reach its audit row."""
    res = client.post(
        "/api/detections/manual",
        json={"geometry": square_poly(-83.754, 42.244), "status": "confirmed"},
        headers={"X-Reviewer": "dana"},
    )
    assert res.status_code == 200
    det_id = res.json()["properties"]["id"]

    events = client.get(f"/api/detections/{det_id}/history").json()["events"]
    assert events[-1]["action"] == "manual_insert"
    assert events[-1]["actor"] == "dana"


def test_recent_detection_events_store_helper(con):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.753, 42.243))
    scan_store.set_status(con, det_id, "confirmed", actor="carol")
    recent = scan_store.recent_detection_events(con, limit=10)
    assert recent
    assert recent[0]["actor"] == "carol"
    assert recent[0]["detection_id"] == det_id


def test_shared_activity_includes_reviewers_and_latest_marks(con, client):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.753, 42.243))
    scan_store.set_status(con, det_id, "confirmed", actor="Momi")
    con.execute("INSERT INTO grid_review_section(cell_id,status,reviewer) VALUES ('r1c1','complete','Sherpa')")
    con.execute(
        "INSERT INTO grid_community_review(cell_id,status,flagged_at,flagged_by,reviewed_at,reviewed_by)"
        " VALUES ('r1c2','reviewed',now(),'Sherpa',now(),'Momi')"
    )
    con.execute("INSERT INTO paint_later_point(lat,lng,cell_id) VALUES (42.25,-83.75,'r1c3')")
    con.commit()

    body = client.get("/api/review-activity").json()
    assert set(body["reviewers"]) == {"Momi", "Sherpa", "unknown"}
    assert {event["action"] for event in body["events"]} == {
        "confirm", "section_complete", "community_flagged", "community_reviewed", "paint_later_queued",
    }
    building = next(event for event in body["events"] if event["kind"] == "building")
    assert building["actor"] == "Momi" and building["record_type"] == "history"
    assert all(event["record_type"] == "latest" for event in body["events"] if event != building)
    assert not any("payload" in event or "lat" in event or "lng" in event for event in body["events"])
    momi = client.get("/api/review-activity", params={"actor": "Momi"}).json()
    assert len(momi["events"]) == 2
    assert all(event["actor"] == "Momi" for event in momi["events"])
    assert set(momi["reviewers"]) == set(body["reviewers"])


def test_shared_activity_filters_before_limit_and_pages_timestamp_ties(con, client):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.753, 42.243))
    for _ in range(4):
        scan_store.record_event(con, det_id, "confirm", actor="Momi", to_status="confirmed")
    for _ in range(60):
        scan_store.record_event(con, det_id, "confirm", actor="Sherpa", to_status="confirmed")
    con.commit()
    first = client.get("/api/review-activity", params={"actor": "Momi", "limit": 2}).json()
    cursor = first["next_cursor"]
    assert len(first["events"]) == 2 and cursor
    second = client.get("/api/review-activity", params={
        "actor": "Momi", "limit": 2, "before_time": cursor["time"], "before_key": cursor["key"],
    }).json()
    assert len(second["events"]) == 2 and second["next_cursor"] is None
    assert len({event["id"] for event in first["events"] + second["events"]}) == 4
    assert client.get("/api/review-activity", params={"actor": "Momi' OR 1=1 --"}).json()["events"] == []


def test_shared_activity_preserves_unnamed_authors_and_sees_new_writes(con, client):
    import scan_store

    assert client.get("/api/review-activity").json()["events"] == []
    det_id = insert_detection(con, geom=square_poly(-83.753, 42.243))
    scan_store.record_event(con, det_id, "confirm", actor="human", to_status="confirmed")
    con.commit()
    body = client.get("/api/review-activity").json()
    assert body["events"][0]["actor"] == "human"
    assert "Momi" not in body["reviewers"]
    scan_store.record_event(con, det_id, "reject", actor="Momi", to_status="rejected")
    con.commit()
    assert client.get("/api/review-activity").json()["events"][0]["actor"] == "Momi"


@pytest.mark.parametrize("params", [
    {"limit": 0}, {"limit": 501}, {"actor": " "}, {"actor": "x" * 121},
    {"before_key": "building:1"}, {"before_time": "2026-10-20T00:00:00Z"},
    {"before_time": "2026-10-20T00:00:00", "before_key": "building:1"},
])
def test_shared_activity_rejects_invalid_filters(client, params):
    assert client.get("/api/review-activity", params=params).status_code == 400


def test_shared_activity_requires_the_configured_key(client, monkeypatch):
    import api_security

    monkeypatch.setattr(api_security, "API_KEY", "activity-secret")
    assert client.get("/api/review-activity").status_code == 401
    assert client.get("/api/review-activity", headers={"X-API-Key": "activity-secret"}).status_code == 200


def test_shared_activity_accepts_grouped_reviewer_filter_without_rewriting_authors(con, client):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.753, 42.243))
    for actor in ("Momi", "human", "unknown", "Sherpa"):
        scan_store.record_event(con, det_id, "confirm", actor=actor)
    con.commit()
    res = client.get("/api/review-activity", params=[("actors", name) for name in ("Momi", "human", "unknown")])
    assert res.status_code == 200
    assert {event["actor"] for event in res.json()["events"]} == {"Momi", "human", "unknown"}
    assert client.get("/api/review-activity", params={"actor": "Momi", "actors": "human"}).status_code == 400
