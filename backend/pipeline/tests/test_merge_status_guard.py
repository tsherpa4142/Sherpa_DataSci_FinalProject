"""Tests for merge-loser status guards and erase transaction integrity."""
from __future__ import annotations

import json

import pytest

import scan_store
from helpers import insert_detection, square_poly


def test_cannot_confirm_merge_loser(con):
    id_a = insert_detection(con, geom=square_poly(-83.75, 42.24), status="pending")
    id_b = insert_detection(con, geom=square_poly(-83.75005, 42.24005), status="pending")
    merged = scan_store.merge_detections(con, [id_a, id_b])
    survivor = int(merged["merged_id"])
    losers = [i for i in (id_a, id_b) if i != survivor]
    assert losers
    loser = losers[0]

    row = con.execute(
        "SELECT review_status, superseded_by FROM detection WHERE id=%s", (loser,)
    ).fetchone()
    assert row["review_status"] == "rejected"
    assert row["superseded_by"] == survivor

    with pytest.raises(ValueError, match="merged into"):
        scan_store.set_status(con, loser, "confirmed")

    # Still rejected / superseded — no resurrection.
    row2 = con.execute(
        "SELECT review_status, superseded_by FROM detection WHERE id=%s", (loser,)
    ).fetchone()
    assert row2["review_status"] == "rejected"
    assert row2["superseded_by"] == survivor


def test_cannot_batch_confirm_merge_loser(con):
    id_a = insert_detection(con, geom=square_poly(-83.76, 42.25), status="pending")
    id_b = insert_detection(con, geom=square_poly(-83.76005, 42.25005), status="pending")
    merged = scan_store.merge_detections(con, [id_a, id_b])
    survivor = int(merged["merged_id"])
    loser = id_a if id_a != survivor else id_b

    with pytest.raises(ValueError, match="superseded"):
        scan_store.set_status_batch(con, [loser], "confirmed")


def test_restore_pending_cannot_resurrect_merged_geometry(con):
    id_a = insert_detection(con, geom=square_poly(-83.77, 42.26), status="pending")
    id_b = insert_detection(con, geom=square_poly(-83.77005, 42.26005), status="pending")
    merged = scan_store.merge_detections(con, [id_a, id_b])
    survivor = int(merged["merged_id"])
    loser = id_a if id_a != survivor else id_b

    with pytest.raises(ValueError, match="merged into"):
        scan_store.set_status(con, loser, "pending")
    with pytest.raises(ValueError, match="superseded"):
        scan_store.set_status_batch(con, [loser], "pending")
    row = con.execute(
        "SELECT review_status, superseded_by FROM detection WHERE id=%s", (loser,)
    ).fetchone()
    assert row["review_status"] == "rejected"
    assert row["superseded_by"] == survivor


def test_batch_rejects_unknown_ids(con):
    with pytest.raises(ValueError, match="unknown detection ids"):
        scan_store.set_status_batch(con, [999_001, 999_002], "confirmed")


def test_merge_preserves_household_identity_and_reports_drift(con):
    import db

    id_a = insert_detection(con, geom=square_poly(-83.78, 42.27), status="confirmed")
    id_b = insert_detection(con, geom=square_poly(-83.78005, 42.27005), status="confirmed")
    for household_id, det_id in enumerate((id_a, id_b), 1):
        con.execute(
            "INSERT INTO household(household_id, stratum_id, source, detection_id, frame_key,"
            " geom, lng, lat) SELECT %s,'s1','confirmed_detection',id,%s,geom,lng,lat"
            " FROM detection WHERE id=%s", (household_id, f"det:{det_id}", det_id),
        )
    con.commit()

    merged = scan_store.merge_detections(con, [id_a, id_b])
    rows = con.execute("SELECT detection_id, frame_key FROM household ORDER BY household_id").fetchall()
    assert rows == [dict(detection_id=i, frame_key=f"det:{i}") for i in (id_a, id_b)]
    assert con.execute("SELECT COUNT(*) n FROM v_frame_drift WHERE drift='stale_in_frame'").fetchone()["n"] == 2


def test_merge_requires_distinct_ids(con):
    det_id = insert_detection(con, geom=square_poly(-83.78, 42.27))
    with pytest.raises(ValueError, match="at least two"):
        scan_store.merge_detections(con, [det_id, det_id])
    assert not scan_store.detection_history(con, det_id)
