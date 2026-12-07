"""Unit tests for auto-filter, insert-time dedup, merge, and coverage."""
from __future__ import annotations

import json

import pytest
from shapely.geometry import mapping, box

from helpers import insert_detection, square_poly



def test_auto_filter_too_small():
    import scan_store
    import config

    assert scan_store._auto_filter_reason(config.MIN_BUILDING_AREA_M2 - 1, 0.5, None) == "too_small"


def test_auto_filter_too_large():
    import scan_store
    import config

    assert scan_store._auto_filter_reason(config.MAX_BUILDING_AREA_M2 + 1, 0.5, None) == "too_large"


def test_auto_filter_not_compact():
    import scan_store
    import config

    assert (
        scan_store._auto_filter_reason(100.0, config.MIN_COMPACTNESS - 0.01, None)
        == "not_compact"
    )


def test_auto_filter_passes():
    import scan_store

    assert scan_store._auto_filter_reason(100.0, 0.5, None) is None


def test_auto_filter_tagged_reason_wins():
    import scan_store

    assert scan_store._auto_filter_reason(100.0, 0.5, "vegetation") == "vegetation"


def test_persist_scan_skips_mask_inside_existing_roof(con):
    """A new mask fully inside a stored footprint is deduped even when IoU is low."""
    import scan_store

    large = square_poly(-83.75, 42.24, 0.001)
    small = square_poly(-83.75, 42.24, 0.00015)
    insert_detection(con, geom=large, status="confirmed")
    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[
            {"type": "Feature", "geometry": small, "properties": {"confidence": 0.9}},
        ],
    )
    assert out["counts"]["pending"] == 0
    assert out["counts"]["by_reason"].get("already_found") == 1


def test_persist_scan_skips_duplicate_iou(con):
    import scan_store

    geom = square_poly(-83.75, 42.24)
    insert_detection(con, geom=geom, status="confirmed")
    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[
            {
                "type": "Feature",
                "geometry": geom,
                "properties": {"confidence": 0.9},
            }
        ],
    )
    assert out["counts"]["skipped"] >= 1
    assert out["counts"]["pending"] == 0


def test_persist_scan_remembers_legacy_rejection(con):
    import scan_store

    geom = square_poly(-83.75, 42.24)
    insert_detection(con, geom=geom, status="rejected")
    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[
            {
                "type": "Feature",
                "geometry": geom,
                "properties": {"confidence": 0.9},
            }
        ],
    )
    assert out["counts"]["pending"] == 0
    assert out["counts"]["skipped"] == 1
    assert out["counts"]["by_reason"]["human_rejected"] == 1


def test_persist_scan_filters_tiny(con):
    import scan_store

    # ~1 m square — below MIN_BUILDING_AREA_M2
    tiny = mapping(box(-83.75, 42.24, -83.75 + 0.000005, 42.24 + 0.000005))
    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[{"type": "Feature", "geometry": tiny, "properties": {"confidence": 0.9}}],
    )
    assert out["counts"]["skipped"] == 1
    assert out["counts"]["pending"] == 0


def test_merge_overlapping_keeps_one(con):
    import scan_store

    a = square_poly(-83.75, 42.24, 0.0002)
    b = square_poly(-83.75 + 0.0001, 42.24, 0.0002)  # overlaps a
    id_a = insert_detection(con, geom=a, status="confirmed")
    id_b = insert_detection(con, geom=b, status="confirmed")
    result = scan_store.merge_detections(con, [id_a, id_b])
    assert result["merged_id"] == min(id_a, id_b)
    # Read the named columns returned by psycopg.
    statuses = {
        r["review_status"]: r["c"]
        for r in con.execute(
            "SELECT review_status, COUNT(*) c FROM detection GROUP BY 1"
        ).fetchall()
    }
    assert statuses.get("confirmed") == 1
    assert statuses.get("rejected") == 1


def test_merge_disjoint_aborts(con):
    import scan_store

    a = square_poly(-83.75, 42.24)
    b = square_poly(-83.78, 42.27)  # far away
    id_a = insert_detection(con, geom=a, status="confirmed")
    id_b = insert_detection(con, geom=b, status="confirmed")
    with pytest.raises(ValueError, match="overlap"):
        scan_store.merge_detections(con, [id_a, id_b])


def test_coverage_pct_with_fake_island(con):
    import db
    import scan_store
    from shapely.geometry import mapping, box

    # Insert a scanned square covering part of the fake city (the test polygon)
    scan = mapping(box(-83.8, 42.20, -83.75, 42.30))  # half the city lon span
    con.execute(
        f"INSERT INTO scanned_area(geom, model, center_lat, center_lng, radius_m)"
        f" VALUES ({db.GEOM_WRITE},%s,%s,%s,%s)",
        (json.dumps(scan), "test", 42.25, -83.775, 500),
    )
    con.commit()
    cov = scan_store.coverage(con)
    assert cov["pct_scanned"] > 40
    assert cov["pct_scanned"] < 60
    assert cov["remaining"] is not None
