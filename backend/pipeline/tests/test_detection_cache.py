"""query_detections re-downloads an outline only when its row version moves.

These pin the cases a stale cache would get wrong: an edited outline, a status
change, two edits inside one transaction (xmin alone does not move), and ids
reused after the table is emptied.
"""
from __future__ import annotations

import json

import pytest

from helpers import insert_detection, square_poly

BBOX = (-84.00, 42.15, -83.70, 42.45)


@pytest.fixture(autouse=True)
def _empty_cache():
    import scan_store

    scan_store._feature_cache.clear()
    yield
    scan_store._feature_cache.clear()


def _move(con, det_id, lng, lat):
    import db

    con.execute(
        f"UPDATE detection SET geom={db.GEOM_WRITE}, lng=%s, lat=%s WHERE id=%s",
        (json.dumps(square_poly(lng, lat)), lng, lat, det_id),
    )


def _lng(feature):
    xs = [p[0] for p in feature["geometry"]["coordinates"][0]]
    return round((min(xs) + max(xs)) / 2, 5)


def test_repeat_query_reuses_cached_outlines(con):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    first = scan_store.query_detections(con, "confirmed", None)
    second = scan_store.query_detections(con, "confirmed", None)
    assert first == second
    assert [f["properties"]["id"] for f in second] == [det_id]
    second[0]["properties"]["status"] = "mutated by caller"
    assert scan_store.query_detections(con, "confirmed", None)[0]["properties"]["status"] == "confirmed"


def test_edited_outline_is_refetched(con):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    assert _lng(scan_store.query_detections(con, "confirmed", BBOX)[0]) == -83.75
    _move(con, det_id, -83.80, 42.24)
    con.commit()
    assert _lng(scan_store.query_detections(con, "confirmed", BBOX)[0]) == -83.80


def test_two_edits_in_one_transaction_are_both_seen(con):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    con.commit()
    _move(con, det_id, -83.80, 42.24)
    assert _lng(scan_store.query_detections(con, "confirmed", None)[0]) == -83.80
    _move(con, det_id, -83.90, 42.24)
    assert _lng(scan_store.query_detections(con, "confirmed", None)[0]) == -83.90
    con.rollback()
    assert _lng(scan_store.query_detections(con, "confirmed", None)[0]) == -83.75


def test_status_change_leaves_the_confirmed_layer(con):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    assert len(scan_store.query_detections(con, "confirmed", None)) == 1
    scan_store.set_status(con, det_id, "rejected", reason="not_a_building")
    assert scan_store.query_detections(con, "confirmed", None) == []
    rejected = scan_store.query_detections(con, "rejected", None)
    assert [f["properties"]["status"] for f in rejected] == ["rejected"]


def test_reused_id_after_truncate_is_not_served_from_cache(con):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    scan_store.query_detections(con, "confirmed", None)
    con.execute("TRUNCATE detection RESTART IDENTITY CASCADE")
    con.commit()
    again = insert_detection(con, geom=square_poly(-83.80, 42.24), status="confirmed")
    assert again == det_id
    assert _lng(scan_store.query_detections(con, "confirmed", None)[0]) == -83.80
