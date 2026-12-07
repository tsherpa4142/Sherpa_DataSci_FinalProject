"""Regression coverage for destructive paths; all data lives in the test schema."""
import asyncio

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import shape

from helpers import insert_detection, square_poly


def test_connect_reuses_a_connection_from_the_same_schema_pool(con):
    """A second checkout must not open another session once one is idle."""
    import config
    import db

    extra = db.connect()
    extra.close()
    pool = db._pools[config.DATABASE_SCHEMA or "public"]
    size = pool.get_stats()["pool_size"]
    again = db.connect()
    try:
        assert again.execute("SELECT current_schema() AS name").fetchone()["name"] == config.DATABASE_SCHEMA
    finally:
        again.close()
    assert pool.get_stats()["pool_size"] == size


def test_missing_area_cannot_fall_back_to_default_schema(tmp_db, monkeypatch):
    import config
    import db

    monkeypatch.setattr(config, "DATABASE_SCHEMA", "nonexistent_review_area")
    with pytest.raises(RuntimeError, match="incomplete"):
        db.connect()


def test_incomplete_area_cannot_fall_back_to_default_tables(con, tmp_db, monkeypatch):
    import config
    import db

    # Even an existing schema must contain the complete set of app relations.
    con.execute("CREATE SCHEMA incomplete_review_test")
    con.commit()
    try:
        monkeypatch.setattr(config, "DATABASE_SCHEMA", "incomplete_review_test")
        with pytest.raises(RuntimeError, match="incomplete"):
            db.connect()
    finally:
        con.execute("DROP SCHEMA incomplete_review_test")
        con.commit()


def test_retired_household_id_survives_three_rebuilds_and_restore(con):
    from enumerate_frame import _write_db, assign_stable_ids

    ids = [insert_detection(con, geom=square_poly(-83.75 + i * .001, 42.24), status="confirmed") for i in range(3)]

    def build(chosen):
        frame = pd.DataFrame([
            dict(source="confirmed_detection", candidate_id=i, lng=-83.75, lat=42.24,
                 stratum_id="s1", geometry=shape(square_poly(-83.75, 42.24)))
            for i in chosen
        ])
        frame, added, removed = assign_stable_ids(frame, {})
        _write_db(frame, added, removed)
        return dict(zip(frame.frame_key, frame.household_id))

    first = build(ids[:2])
    build(ids[:1])  # retire the highest number
    third = build([ids[0], ids[2]])
    assert third[f"det:{ids[0]}"] == first[f"det:{ids[0]}"]
    assert third[f"det:{ids[2]}"] > max(first.values())
    restored = build(ids)
    assert restored[f"det:{ids[1]}"] == first[f"det:{ids[1]}"]


def test_cross_site_post_is_blocked_before_mutation(con, monkeypatch):
    import api_security
    import review_api

    monkeypatch.setattr(api_security, "API_KEY", "")
    monkeypatch.setattr(api_security, "REVIEW_API_HOST", "127.0.0.1")
    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24))
    client = TestClient(review_api.app)
    response = client.post(f"/api/detections/{det_id}/reject", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    assert con.execute("SELECT review_status FROM detection WHERE id=%s", (det_id,)).fetchone()["review_status"] == "pending"
    response = client.post(f"/api/detections/{det_id}/confirm", headers={"Origin": "http://localhost:5181"})
    assert response.status_code == 200


def test_chunked_body_limit_is_enforced_without_content_length(monkeypatch):
    import api_security

    monkeypatch.setattr(api_security, "MAX_REQUEST_BODY_BYTES", 5)
    invoked = []
    sent = []
    chunks = iter([
        {"type": "http.request", "body": b"123", "more_body": True},
        {"type": "http.request", "body": b"456", "more_body": False},
    ])

    async def app(scope, receive, send):
        invoked.append(True)

    async def receive():
        return next(chunks)

    async def send(message):
        sent.append(message)

    asyncio.run(api_security.RequestSafetyMiddleware(app)(
        {"type": "http", "method": "POST", "headers": []}, receive, send,
    ))
    assert not invoked
    assert sent[0]["status"] == 413


def test_non_ascii_api_key_is_rejected_not_server_error(monkeypatch):
    from fastapi import HTTPException
    import api_security

    monkeypatch.setattr(api_security, "API_KEY", "expected-key")
    with pytest.raises(HTTPException) as exc:
        api_security._validate_key("invalid-\u00e9")
    assert exc.value.status_code == 401


def test_erase_undo_restores_confirmed_and_pending_without_losing_history(con):
    import scan_store

    a = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    b = insert_detection(con, geom=square_poly(-83.76, 42.25), status="pending")
    erased = scan_store.erase_detections(con, [a, b])
    assert erased["erased"] == 2
    scan_store.undo_erase(con, erased["event_ids"])
    states = con.execute("SELECT id, review_status FROM detection ORDER BY id").fetchall()
    assert [r["review_status"] for r in states] == ["confirmed", "pending"]
    assert [e["action"] for e in scan_store.detection_history(con, a)] == ["erase", "undo_erase"]


def test_erase_undo_does_not_overwrite_another_reviewers_change(con):
    import scan_store

    a = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    b = insert_detection(con, geom=square_poly(-83.76, 42.25), status="confirmed")
    erased = scan_store.erase_detections(con, [a, b])
    scan_store.set_status(con, b, "confirmed", actor="second-reviewer")
    con.commit()
    with pytest.raises(ValueError, match="changed after"):
        scan_store.undo_erase(con, erased["event_ids"])
    # The entire undo is refused, rather than partially reverting the batch.
    states = con.execute("SELECT review_status FROM detection ORDER BY id").fetchall()
    assert [r["review_status"] for r in states] == ["rejected", "confirmed"]


def test_erase_undo_api_persists_across_connections(con, monkeypatch):
    import api_security
    import review_api

    monkeypatch.setattr(api_security, "API_KEY", "")
    api_security.reset_rate_limits()
    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    client = TestClient(review_api.app)
    erase = client.post("/api/detections/erase", json={"ids": [det_id]})
    assert erase.status_code == 200, erase.text
    undo = client.post("/api/detections/undo-erase", json={"ids": erase.json()["event_ids"]})
    assert undo.status_code == 200, undo.text
    assert con.execute("SELECT review_status FROM detection WHERE id=%s", (det_id,)).fetchone()["review_status"] == "confirmed"
    again = client.post("/api/detections/undo-erase", json={"ids": erase.json()["event_ids"]})
    assert again.status_code == 409


def test_sequence_resync_does_not_reuse_retired_ids(con):
    insert_detection(con, geom=square_poly(-83.75, 42.24))
    retired = insert_detection(con, geom=square_poly(-83.76, 42.25))
    con.execute("DELETE FROM detection WHERE id=%s", (retired,))
    con.execute("SELECT resync_sequences()")
    con.commit()
    new_id = insert_detection(con, geom=square_poly(-83.77, 42.26))
    assert new_id > retired


def test_agent_rejects_mismatched_map_area_before_executing(tmp_db, monkeypatch):
    import review_api
    import api_security

    monkeypatch.setattr(api_security, "API_KEY", "")
    api_security.reset_rate_limits()
    client = TestClient(review_api.app)
    response = client.post("/api/agent/tools/invoke", json={
        "tool": "get_stats", "input": {}, "map_context": {"areaSlug": "outside_study"},
    }, headers={"X-CV-Area": "ann_arbor"})
    assert response.status_code == 409


def test_agent_cache_is_bound_to_its_area(monkeypatch):
    from agent import session
    from agent.schemas import AgentSession
    from fastapi import HTTPException

    monkeypatch.setattr(session, "_sessions", {
        "other-area": AgentSession(session_id="other-area", area_slug="outside_study"),
    })
    assert session.get_session("other-area") is None
    with pytest.raises(HTTPException) as exc:
        session.get_or_create("other-area")
    assert exc.value.status_code == 409




def test_runtime_role_can_review_but_not_rewrite_history(con, tmp_db):
    from pathlib import Path
    import psycopg
    import scan_store

    repo = Path(__file__).resolve().parents[3]
    # Apply policies only to our disposable schema, never public/shared tables.
    role_sql = (repo / "db_schema/reviewer_role.sql").read_text().replace(
        "ARRAY['a2_footprints']", f"ARRAY['{tmp_db}']"
    )
    con.execute(role_sql)
    con.commit()
    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24))
    with con.transaction():
        con.execute("SET LOCAL ROLE review_app")
        scan_store.set_status(con, det_id, "confirmed")
        assert scan_store.detection_history(con, det_id)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with con.transaction():
                con.execute("UPDATE detection_event SET actor='forged' WHERE detection_id=%s", (det_id,))
        removed = con.execute("DELETE FROM detection_event WHERE detection_id=%s", (det_id,))
        assert removed.rowcount == 0
    assert scan_store.detection_history(con, det_id)[0]["actor"] == "human"


def test_overlapping_scans_with_different_bboxes_do_not_duplicate_roofs(con):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import scan_store

    ready = Barrier(4)

    def persist(offset):
        with scan_store.connect() as worker:
            ready.wait(timeout=10)
            return scan_store.persist_scan(
                worker, model="test", bbox=(-83.76 - offset * .001, 42.23, -83.74, 42.25),
                center=(42.24, -83.75), radius_m=200,
                features=[{"type": "Feature", "geometry": square_poly(-83.75, 42.24),
                           "properties": {"confidence": .9}}],
            )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(persist, range(4)))
    assert sum(result["counts"]["pending"] for result in results) == 1
    assert con.execute("SELECT COUNT(*) n FROM detection").fetchone()["n"] == 1
