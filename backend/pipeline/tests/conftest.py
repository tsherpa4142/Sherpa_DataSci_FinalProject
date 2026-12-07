"""Shared fixtures for accuracy unit tests — an isolated Postgres schema, never
the live `public` review data.

Why a schema instead of SQLite's old "fresh tmp file per test":
    Postgres is shared and always running, so there's no file to swap out.
    `config.DATABASE_SCHEMA` plays the same role `config.DB_PATH` used to: set
    once per test, it points every connection opened during that test — the
    test's own `con` fixture *and* every connection review_api.py's handlers
    open independently via TestClient — at the same private namespace via
    Postgres's search_path (see backend/pipeline/db.py). A transaction-rollback
    approach doesn't work here because review_api.py opens a fresh connection
    per request; only a shared schema is visible to all of them at once.

    The schema itself is created once per test session (real DDL, not cheap);
    each test then gets a clean slate via TRUNCATE ... RESTART IDENTITY, which
    also resets the id sequences so tests that assert on `id == 1` keep working
    exactly as they did against a fresh SQLite file.
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import uuid
from urllib.parse import urlparse
from pathlib import Path

import psycopg
import pytest
from shapely.geometry import box, mapping

PIPELINE = Path(__file__).resolve().parents[1]
REPO = PIPELINE.parents[1]
sys.path.insert(0, str(PIPELINE))

POSTGRES_SCHEMA_SQL = next((REPO / "db_schema" / "migrations").glob("*_ann_arbor_footprints.sql")).read_text().split("-- SCHEMA BODY", 1)[1].replace("REVOKE ALL ON SCHEMA a2_footprints FROM PUBLIC;", "")
TEST_SCHEMA = "pytest_" + uuid.uuid4().hex

# All tables truncated between tests. schema_migrations is bookkeeping applied
# once at schema-creation time, not per-test state, so it's left alone.
TABLES = [
    "candidate",
    "review",
    "scanned_area",
    "detection",
    "detection_event",
    "household",
    "household_identity",
    "frame_build",
    "ai_building_check",
    "ai_duplicate_check",
    "grid_review_section",
    "grid_community_review",
    "paint_later_point",
    "agent_sessions",
    "baseline_footprint",
    "scan_grid_cell",
]


def _require_database_url() -> str:
    # Never inherit the application's live connection string for destructive tests.
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url or urlparse(url).hostname not in ("localhost", "127.0.0.1", "::1"):
        pytest.exit(
            "Set TEST_DATABASE_URL to a disposable LOCAL Postgres database. "
            "The live DATABASE_URL is never used for tests.",
            returncode=1,
        )
    return url


@pytest.fixture(scope="session", autouse=True)
def _pytest_schema():
    """Create a uniquely named schema; never modify another schema's views."""
    url = _require_database_url()
    import config

    # API handlers open their own connections, so override config as well.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DATABASE_URL", url)
        patch.setattr(config, "DATABASE_URL", url)
        # The test database is local by design; the shared-database write guard
        # is exercised explicitly in test_shared_database.py.
        patch.setattr(config, "ALLOW_LOCAL_DATABASE", True)
        with psycopg.connect(url, autocommit=True) as con:
            # Keep the shared extension outside disposable schemas. Otherwise
            # DROP SCHEMA CASCADE removes PostGIS and parallel runs cannot see it.
            con.execute("CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public")
            con.execute(f"CREATE SCHEMA {TEST_SCHEMA}")
            try:
                with con.transaction():
                    con.execute(f"SET LOCAL search_path TO {TEST_SCHEMA}, public, extensions")
                    con.execute(POSTGRES_SCHEMA_SQL)
                yield
            finally:
                import db

                db.close_pools()
                con.execute(f"DROP SCHEMA {TEST_SCHEMA} CASCADE")


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    """Point the app at the isolated test schema with an empty, freshly-seeded
    reference directory — the direct successor to the old tmp-SQLite-file fixture.
    """
    import areas
    import config
    import scan_store

    url = _require_database_url()
    con = psycopg.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute(f"SET search_path TO {TEST_SCHEMA}, public, extensions")
            cur.execute(
                f"TRUNCATE TABLE {', '.join(TABLES)} RESTART IDENTITY CASCADE"
            )
        con.commit()
    finally:
        con.close()

    # Process-global memoisation caches in scan_store — previously invalidated
    # for free because every test got a distinct config.DB_PATH baked into
    # their cache keys. One shared schema across the whole pytest run needs an
    # explicit reset instead, or a coincidental (count, max_id) match between
    # two unrelated tests would silently return a prior test's stale result.
    # Both are dicts keyed by area slug (see scan_store.py) since the area
    # work — clearing the whole dict is fine here since every test runs under
    # the default "ann_arbor" area unless it explicitly sets X-CV-Area.
    scan_store._coverage_cache.clear()
    scan_store._missing_cache.clear()

    ref = tmp_path / "reference"
    ref.mkdir()
    (ref / "city-boundary.geojson").write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": mapping(box(-83.8, 42.20, -83.7, 42.30)),
                    }
                ],
            }
        )
    )

    monkeypatch.setattr(config, "DATABASE_SCHEMA", TEST_SCHEMA)
    monkeypatch.setattr(config, "REFERENCE_DIR", ref)
    # areas.AREAS["ann_arbor"] captures config.REFERENCE_DIR / CITY_BOUNDARY_PATH
    # once, at import time (it's a frozen dataclass) — monkeypatching config
    # above does not retroactively change it. Tests that exercise the live
    # areas.current_area().reference_dir / .boundary_path path (coverage,
    # Microsoft-footprints lookup) need the registry entry itself swapped too.
    monkeypatch.setitem(
        areas.AREAS,
        "ann_arbor",
        dataclasses.replace(
            areas.AREAS["ann_arbor"],
            reference_dir=ref,
            boundary_path=ref / "city-boundary.geojson",
        ),
    )
    yield TEST_SCHEMA


@pytest.fixture()
def con(tmp_db):
    import scan_store

    c = scan_store.connect()
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _reset_request_limits():
    """Each test is an independent client session; limits still apply within a test."""
    import api_security
    api_security.reset_rate_limits()
    yield
    api_security.reset_rate_limits()
