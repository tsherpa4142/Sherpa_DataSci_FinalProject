"""Two reviewers, one database: local-copy write guard, change tokens, attribution."""
from __future__ import annotations

import psycopg
import pytest
from fastapi.testclient import TestClient

import config
import db
from helpers import insert_detection, square_poly

SUPABASE_POOLER = (
    "postgresql://postgres.abcdefghijklmnop:secret@aws-0-ca-central-1.pooler.supabase.com:5432/postgres"
)


@pytest.fixture()
def client(tmp_db, monkeypatch):
    import review_api

    fake = [
        ("r0c0", (-83.75, 42.24, -83.74, 42.25)),
        ("r0c1", (-83.74, 42.24, -83.73, 42.25)),
    ]
    monkeypatch.setattr(review_api, "_grid_land_cells", lambda: fake)
    return TestClient(review_api.app)


@pytest.mark.parametrize(
    "url, kind",
    [
        (SUPABASE_POOLER, "shared"),
        ("postgresql://postgres:pw@db.abcdefghijklmnop.supabase.co:5432/postgres", "shared"),
        ("host=db.example.org dbname=cv user=cv", "shared"),
        ("postgresql://cvapp:pw@127.0.0.1:5432/cv_footprints", "local"),
        ("postgresql://cvapp@localhost/cv_footprints", "local"),
        ("postgresql:///cv_footprints", "local"),
        ("host=/tmp dbname=cv_footprints", "local"),
    ],
)
def test_database_target_classifies_url(url, kind):
    target = db.database_target(url)
    assert target["kind"] == kind
    # The label is shown in the UI and /api/health: never the host or password.
    assert "secret" not in target["label"] and "pw" not in target["label"]
    assert "pooler" not in target["label"] and "127.0.0.1" not in target["label"]


def test_managed_postgis_is_writable_with_local_mode(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_MODE", "local")
    monkeypatch.setattr(config, "DATABASE_URL", config.LOCAL_DATABASE_URL)
    monkeypatch.setattr(config, "ALLOW_LOCAL_DATABASE", False)
    assert db.database_target() == {
        "kind": "local", "label": "Local Ann Arbor PostGIS", "writes_allowed": True,
    }
    db.require_writable_database()

    monkeypatch.setattr(config, "DATABASE_MODE", "supabase")
    assert not db.database_target()["writes_allowed"]


def test_managed_pool_drops_disconnected_idle_connection(tmp_db, monkeypatch):
    # Use the test schema and terminate only the idle connection this test took.
    db.close_pools()
    monkeypatch.setattr(config, "is_managed_local_database", lambda url: True)
    try:
        with db.connect() as conn:
            before = conn.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"]

        with psycopg.connect(config.DATABASE_URL, autocommit=True) as admin:
            assert admin.execute("SELECT pg_terminate_backend(%s, 1000)", (before,)).fetchone()[0]

        with db.connect() as conn:
            assert conn.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"] != before
    finally:
        db.close_pools()


def test_local_database_blocks_writes_unless_allowed(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", "postgresql://cvapp:pw@127.0.0.1:5432/cv")
    monkeypatch.setattr(config, "ALLOW_LOCAL_DATABASE", False)
    assert db.database_target()["writes_allowed"] is False
    assert "app-owned" in (db.local_write_block_reason() or "").lower()

    monkeypatch.setattr(config, "ALLOW_LOCAL_DATABASE", True)
    assert db.local_write_block_reason() is None

    monkeypatch.setattr(config, "ALLOW_LOCAL_DATABASE", False)
    monkeypatch.setattr(config, "DATABASE_URL", SUPABASE_POOLER)
    assert db.local_write_block_reason() is None


def test_mutations_refused_on_local_copy_but_reads_work(client, con, monkeypatch):
    det_id = insert_detection(con, geom=square_poly(-83.745, 42.245))
    monkeypatch.setattr(config, "ALLOW_LOCAL_DATABASE", False)

    health = client.get("/api/health").json()
    assert health["database_target"]["kind"] == "local"
    assert health["database_target"]["writes_allowed"] is False

    for res in (
        client.post(f"/api/detections/{det_id}/confirm"),
        client.post("/api/grid-review/sections/r0c0/complete"),
        client.post(
            "/api/detections/manual",
            json={"geometry": square_poly(-83.746, 42.246), "status": "confirmed"},
        ),
    ):
        assert res.status_code == 409
        assert "local database" in res.json()["detail"]

    assert client.get("/api/detections?status=pending").status_code == 200
    assert client.get("/api/grid-review/summary").json()["complete"] == 0
    row = con.execute("SELECT review_status FROM detection WHERE id=%s", (det_id,)).fetchone()
    assert row["review_status"] == "pending"


def test_agent_write_tools_refused_on_local_copy(tmp_db, monkeypatch):
    from agent.executor import execute_tool
    from agent.schemas import AgentMapContext

    monkeypatch.setattr(config, "ALLOW_LOCAL_DATABASE", False)
    ctx = AgentMapContext()
    blocked = execute_tool("complete_grid_cell", {"cell_id": "r0c0"}, ctx)
    assert blocked.ok is False and "local database" in (blocked.error or "")
    assert execute_tool("get_detection_stats", {"light": True}, ctx).ok is True


def test_sync_state_moves_on_other_reviewers_changes(client, con):
    first = client.get("/api/sync-state").json()
    assert client.get("/api/sync-state").json() == first

    det_id = insert_detection(con, geom=square_poly(-83.745, 42.245))
    after_insert = client.get("/api/sync-state").json()
    assert after_insert["detections"] != first["detections"]
    assert after_insert["grid"] == first["grid"]

    client.post(f"/api/detections/{det_id}/confirm")
    after_confirm = client.get("/api/sync-state").json()
    assert after_confirm["detections"] != after_insert["detections"]

    client.post("/api/grid-review/sections/r0c0/complete")
    after_grid = client.get("/api/sync-state").json()
    assert after_grid["grid"] != after_confirm["grid"]

    client.post("/api/grid-review/sections/r0c0/pending")
    assert client.get("/api/sync-state").json()["grid"] != after_grid["grid"]


def test_grid_statuses_record_who_finished_each_cell(client):
    assert client.get("/api/grid-review/statuses").json() == {"cells": {}}

    done = client.post("/api/grid-review/sections/r0c1/complete", headers={"X-Reviewer": "colleague"})
    # The person who just marked the cell still sees their name on the write
    # response. Public reads used by every open map do not repeat it.
    assert done.json()["reviewer"] == "colleague"
    cells = client.get("/api/grid-review/statuses").json()["cells"]
    assert set(cells) == {"r0c1"}
    assert cells["r0c1"]["status"] == "complete"
    assert cells["r0c1"]["reviewer"] is None
    assert cells["r0c1"]["completed_at"]

    props = {
        f["properties"]["id"]: f["properties"]
        for f in client.get("/api/grid-review/sections").json()["features"]
    }
    assert props["r0c1"]["reviewer"] is None
    assert props["r0c0"]["reviewer"] is None

    client.post("/api/grid-review/sections/r0c1/pending")
    assert client.get("/api/grid-review/statuses").json() == {"cells": {}}
