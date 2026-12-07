"""Tests for the detection audit trail, merge provenance, and reject memory.

The point of these is provenance: after any action that removes a building from
the frame, it must still be possible to say who did it, why, and what the
footprint looked like beforehand.
"""
from __future__ import annotations

import json

import pytest
from shapely.geometry import mapping

from helpers import insert_detection, square_poly


def _actions(con, det_id):
    return [e["action"] for e in __import__("scan_store").detection_history(con, det_id)]


def test_confirm_and_reject_are_recorded(con):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24))
    scan_store.set_status(con, det_id, "confirmed")
    scan_store.set_status(con, det_id, "rejected", reason="not_a_building")

    events = scan_store.detection_history(con, det_id)
    assert [e["action"] for e in events] == ["confirm", "reject"]
    assert events[0]["from_status"] == "pending"
    assert events[1]["reason"] == "not_a_building"
    assert all(e["actor"] == "human" for e in events)


def test_restore_clears_reason_and_leaves_a_trail(con):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24))
    scan_store.set_status(con, det_id, "rejected", reason="vegetation")
    scan_store.set_status(con, det_id, "pending")

    row = con.execute(
        "SELECT review_status, filter_reason FROM detection WHERE id=%s", (det_id,)
    ).fetchone()
    assert row["review_status"] == "pending"
    assert row["filter_reason"] is None
    assert _actions(con, det_id) == ["reject", "restore"]


def test_merge_records_provenance_and_prior_geometry(con):
    import scan_store

    a = square_poly(-83.75, 42.24, 0.0002)
    b = square_poly(-83.75 + 0.0001, 42.24, 0.0002)
    id_a = insert_detection(con, geom=a, status="confirmed")
    id_b = insert_detection(con, geom=b, status="confirmed")
    result = scan_store.merge_detections(con, [id_a, id_b])
    loser = result["rejected_ids"][0]

    row = con.execute(
        "SELECT review_status, filter_reason, superseded_by FROM detection WHERE id=%s",
        (loser,),
    ).fetchone()
    assert row["review_status"] == "rejected"
    assert row["superseded_by"] == result["merged_id"]
    assert row["filter_reason"] == f"merged_into_{result['merged_id']}"

    absorbed = scan_store.detection_history(con, loser)[-1]
    assert absorbed["action"] == "merge_absorbed"
    # The outline is only recoverable from the event payload after the merge.
    assert absorbed["payload"]["previous_geometry"]["type"] == "Polygon"

    target = scan_store.detection_history(con, result["merged_id"])[-1]
    assert target["action"] == "merge_target"
    assert target["payload"]["absorbed_ids"] == result["rejected_ids"]


def test_merged_losers_are_not_flagged_as_unexplained(con):
    import scan_store

    a = square_poly(-83.75, 42.24, 0.0002)
    b = square_poly(-83.75 + 0.0001, 42.24, 0.0002)
    scan_store.merge_detections(
        con,
        [
            insert_detection(con, geom=a, status="confirmed"),
            insert_detection(con, geom=b, status="confirmed"),
        ],
    )
    assert con.execute("SELECT COUNT(*) n FROM v_rejected_without_reason").fetchone()["n"] == 0


def test_reviewed_rejection_is_not_resurrected_by_a_rescan(con):
    import scan_store

    geom = square_poly(-83.75, 42.24)
    det_id = insert_detection(con, geom=geom)
    scan_store.set_status(con, det_id, "rejected", reason="not_a_building")

    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[{"type": "Feature", "geometry": geom, "properties": {"confidence": 0.9}}],
    )
    assert out["counts"]["pending"] == 0
    assert out["counts"]["by_reason"].get("human_rejected") == 1


def test_revalidate_reject_is_not_resurrected_by_a_rescan(con):
    """Automated revalidation writes revalidate_reject, not reject — still must stick."""
    import scan_store

    geom = square_poly(-83.75, 42.24)
    det_id = insert_detection(con, geom=geom, status="confirmed")
    scan_store.reject_with_reasons(con, [(det_id, "vegetation")])

    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[{"type": "Feature", "geometry": geom, "properties": {"confidence": 0.9}}],
    )
    assert out["counts"]["pending"] == 0
    assert out["counts"]["by_reason"].get("human_rejected") == 1


def test_confirm_clears_filter_reason(con):
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24), status="pending")
    scan_store.set_status(con, det_id, "rejected", reason="vegetation")
    scan_store.set_status(con, det_id, "confirmed", actor="reviewer")
    row = con.execute(
        "SELECT review_status, filter_reason FROM detection WHERE id=%s", (det_id,)
    ).fetchone()
    assert row["review_status"] == "confirmed"
    assert row["filter_reason"] is None


def test_allow_redetect_overrides_reject_memory(con):
    import scan_store

    geom = square_poly(-83.75, 42.24)
    scan_store.set_status(
        con, insert_detection(con, geom=geom), "rejected", reason="not_a_building"
    )
    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[{"type": "Feature", "geometry": geom, "properties": {"confidence": 0.9}}],
        allow_redetect=True,
    )
    assert out["counts"]["pending"] == 1


def test_erased_buildings_stay_redetectable(con):
    """Erase means "that scan output was junk", not "this is not a building"."""
    import scan_store

    geom = square_poly(-83.75, 42.24)
    insert_detection(con, geom=geom, status="confirmed")
    erased = scan_store.erase_in_circle(con, (42.24, -83.75), 300)
    assert erased["erased"] == 1

    row = con.execute(
        "SELECT filter_reason FROM detection WHERE id=%s", (erased["ids"][0],)
    ).fetchone()
    assert row["filter_reason"] == "erased_by_reviewer"
    assert _actions(con, erased["ids"][0]) == ["erase"]

    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[{"type": "Feature", "geometry": geom, "properties": {"confidence": 0.9}}],
    )
    assert out["counts"]["pending"] == 1


def test_batch_revalidation_writes_one_event_per_row(con):
    import scan_store

    ids = [
        insert_detection(con, geom=square_poly(-83.75 + i * 0.001, 42.24), status="confirmed")
        for i in range(3)
    ]
    result = scan_store.reject_with_reasons(
        con, [(ids[0], "vegetation"), (ids[1], "vegetation"), (ids[2], "open_field")]
    )
    assert result["rejected"] == 3
    assert result["by_reason"] == {"vegetation": 2, "open_field": 1}
    for det_id in ids:
        events = scan_store.detection_history(con, det_id)
        assert events[-1]["action"] == "revalidate_reject"
        assert events[-1]["actor"] == "revalidate"
    # Already-rejected rows are not re-rejected on a second pass.
    assert scan_store.reject_with_reasons(con, [(ids[0], "vegetation")])["rejected"] == 0


def test_invalid_scan_geometry_is_repaired_not_stored_raw(con):
    import scan_store

    # Bow-tie: self-intersecting, so area/perimeter are meaningless until repaired.
    bowtie = {
        "type": "Polygon",
        "coordinates": [
            [
                [-83.7500, 42.2400],
                [-83.7498, 42.2402],
                [-83.7500, 42.2402],
                [-83.7498, 42.2400],
                [-83.7500, 42.2400],
            ]
        ],
    }
    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(-83.76, 42.23, -83.74, 42.25),
        center=(42.24, -83.75),
        radius_m=200,
        features=[{"type": "Feature", "geometry": bowtie, "properties": {"confidence": 0.9}}],
    )
    stored = con.execute("SELECT ST_AsGeoJSON(geom) AS geometry FROM detection").fetchall()
    for row in stored:
        from shapely.geometry import shape

        assert shape(json.loads(row["geometry"])).is_valid
    # Either repaired and kept, or skipped — never stored invalid.
    assert out["counts"]["pending"] + out["counts"]["skipped"] == 1


def test_geom_index_tracks_inserts_updates_and_deletes(con):
    """PostGIS equivalent of the old detection_rtree shadow-table test.

    There is no shadow table to sync anymore — idx_detection_geom is a GIST
    index directly on the `geom` column, maintained by Postgres itself on every
    write. What matters behaviourally is unchanged: a bbox query finds a
    detection where it currently is, not where it used to be, and stops
    finding it once it's gone. Exercised through query_detections' bbox path
    (ST_Intersects against idx_detection_geom), the real code path the map uses.
    """
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24))
    near_original = (-83.76, 42.23, -83.74, 42.25)
    near_moved = (-83.91, 42.34, -83.89, 42.36)

    found = scan_store.query_detections(con, None, near_original)
    assert [f["properties"]["id"] for f in found] == [det_id]
    assert scan_store.query_detections(con, None, near_moved) == []

    con.execute(
        "UPDATE detection SET lng=-83.90, lat=42.35,"
        " geom=ST_SetSRID(ST_MakePoint(-83.90, 42.35), 4326) WHERE id=%s",
        (det_id,),
    )
    con.commit()
    assert scan_store.query_detections(con, None, near_original) == []
    moved = scan_store.query_detections(con, None, near_moved)
    assert [f["properties"]["id"] for f in moved] == [det_id]

    con.execute("DELETE FROM detection WHERE id=%s", (det_id,))
    con.commit()
    assert scan_store.query_detections(con, None, near_moved) == []
