"""Tests for the stats hot path: light mode, caching, and same-scan dedup.

These guard the Phase 1 performance work. Each of them would still "pass" if the
optimisation were reverted to something correct-but-slow, except where the cache
could go stale — that part is a correctness risk, so it is asserted directly.
"""
from __future__ import annotations

import json

from shapely.geometry import box, mapping

from helpers import insert_detection, square_poly


def _record_scan(con, west=-83.80, south=42.20, east=-83.75, north=42.30):
    import db

    con.execute(
        f"INSERT INTO scanned_area(geom, model, center_lat, center_lng, radius_m)"
        f" VALUES ({db.GEOM_WRITE},%s,%s,%s,%s)",
        (json.dumps(mapping(box(west, south, east, north))), "test", 42.25, -83.775, 500),
    )
    con.commit()


def test_light_stats_skip_expensive_fields(con):
    import scan_store

    insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    _record_scan(con)

    light = scan_store.stats(con, light=True)
    assert light["confirmed"] == 1
    assert light["scans"] == 1
    assert light["light"] is True
    # The two fields that walk every geometry are omitted, not computed.
    assert light["pct_scanned"] is None
    assert light["candidate_missing"] is None

    full = scan_store.stats(con)
    assert full["confirmed"] == 1
    assert full["pct_scanned"] is not None
    # Stated explicitly so a client can tell a current coverage figure apart from
    # one that was never in the response.
    assert full["light"] is False


def test_coverage_cache_invalidates_when_a_scan_is_added(con):
    import scan_store

    _record_scan(con, west=-83.80, east=-83.79)
    first = scan_store.coverage(con)["pct_scanned"]
    # Same inputs must not recompute, but must return the same answer.
    assert scan_store.coverage(con)["pct_scanned"] == first

    _record_scan(con, west=-83.79, east=-83.75)
    assert scan_store.coverage(con)["pct_scanned"] > first


def test_persist_scan_dedupes_within_one_scan(con):
    """Two masks on the same roof in a single scan still collapse to one row.

    The spatial index is now built once per scan instead of after every insert,
    so rows added earlier in the same scan need an explicit check.
    """
    import scan_store

    geom = square_poly(-83.75, 42.24, 0.0002)
    nudged = square_poly(-83.75 + 0.00002, 42.24, 0.0002)
    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[
            {"type": "Feature", "geometry": geom, "properties": {"confidence": 0.9}},
            {"type": "Feature", "geometry": nudged, "properties": {"confidence": 0.8}},
        ],
    )
    assert out["counts"]["pending"] == 1
    assert out["counts"]["by_reason"].get("already_found") == 1


def test_persist_scan_dedupes_large_after_small_in_one_scan(con):
    import scan_store

    small = square_poly(-83.75, 42.24, 0.00015)
    large = square_poly(-83.75, 42.24, 0.0004)
    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[
            {"type": "Feature", "geometry": small, "properties": {"confidence": 0.9}},
            {"type": "Feature", "geometry": large, "properties": {"confidence": 0.85}},
        ],
    )
    assert out["counts"]["pending"] == 1
    assert out["counts"]["by_reason"].get("already_found") == 1
