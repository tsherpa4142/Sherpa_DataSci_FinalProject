"""Tests for scan undo: reverse a pending scan without touching reviewed roofs."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from helpers import square_poly


def _persist_one(con, *, lng=-83.75, lat=42.24, status="pending"):
    import scan_store

    geom = square_poly(lng, lat)
    out = scan_store.persist_scan(
        con,
        model="test",
        bbox=(lng - 0.01, lat - 0.01, lng + 0.01, lat + 0.01),
        center=(lat, lng),
        radius_m=200,
        features=[{"type": "Feature", "geometry": geom, "properties": {"confidence": 0.9}}],
        default_status=status,
    )
    con.commit()
    return out


def test_undo_scan_removes_pending_detections_and_coverage(con):
    import scan_store

    out = _persist_one(con)
    scan_id = out["scan_id"]
    det_ids = [m["id"] for m in out["ids"] if m["id"] is not None]
    assert det_ids
    assert con.execute("SELECT COUNT(*) n FROM scanned_area").fetchone()["n"] == 1
    assert con.execute("SELECT COUNT(*) n FROM detection").fetchone()["n"] == 1

    result = scan_store.undo_scan(con, scan_id)
    con.commit()
    assert result == {
        "scan_id": scan_id,
        "removed_detections": len(det_ids),
        "removed_scanned_area": True,
    }
    assert con.execute("SELECT COUNT(*) n FROM scanned_area").fetchone()["n"] == 0
    assert con.execute("SELECT COUNT(*) n FROM detection").fetchone()["n"] == 0
    assert (
        con.execute("SELECT COUNT(*) n FROM detection_event").fetchone()["n"] == 0
    )


def test_undo_scan_removes_untouched_auto_confirmed_results(con):
    import scan_store

    out = _persist_one(con, status="confirmed")
    det_id = next(m["id"] for m in out["ids"] if m["id"] is not None)
    assert con.execute("SELECT review_status FROM detection WHERE id=%s", (det_id,)).fetchone()["review_status"] == "confirmed"
    result = scan_store.undo_scan(con, out["scan_id"])
    con.commit()
    assert result["removed_detections"] == 1
    assert not con.execute("SELECT id FROM detection WHERE id=%s", (det_id,)).fetchone()


def test_undo_auto_confirmed_scan_preserves_later_review_history(con):
    import scan_store

    out = _persist_one(con, status="confirmed")
    det_id = next(m["id"] for m in out["ids"] if m["id"] is not None)
    scan_store.set_status(con, det_id, "confirmed", actor="Sherpa")
    con.commit()
    before = scan_store.detection_history(con, det_id)
    with pytest.raises(ValueError, match="history"):
        scan_store.undo_scan(con, out["scan_id"])
    assert scan_store.detection_history(con, det_id) == before
    assert con.execute("SELECT id FROM detection WHERE id=%s", (det_id,)).fetchone()


def test_undo_scan_blocked_when_any_detection_reviewed(con):
    import scan_store

    out = _persist_one(con)
    scan_id = out["scan_id"]
    det_id = next(m["id"] for m in out["ids"] if m["id"] is not None)
    scan_store.set_status(con, det_id, "confirmed")
    con.commit()

    with pytest.raises(ValueError, match="already reviewed"):
        scan_store.undo_scan(con, scan_id)

    assert con.execute(
        "SELECT COUNT(*) n FROM scanned_area WHERE id=%s", (scan_id,)
    ).fetchone()["n"] == 1
    assert con.execute(
        "SELECT review_status FROM detection WHERE id=%s", (det_id,)
    ).fetchone()["review_status"] == "confirmed"


def test_undo_scan_unknown_id(con):
    import scan_store

    with pytest.raises(KeyError, match="unknown scan_id"):
        scan_store.undo_scan(con, 999_999)


def test_undo_scan_api_round_trip(client, con):
    out = _persist_one(con)
    scan_id = out["scan_id"]

    res = client.post(f"/api/scans/{scan_id}/undo")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["scan_id"] == scan_id
    assert body["removed_detections"] >= 1
    assert body["removed_scanned_area"] is True

    blocked = client.post(f"/api/scans/{scan_id}/undo")
    assert blocked.status_code == 404


def test_undo_scan_api_blocked_after_confirm(client, con):
    import scan_store

    out = _persist_one(con)
    scan_id = out["scan_id"]
    det_id = next(m["id"] for m in out["ids"] if m["id"] is not None)
    scan_store.set_status(con, det_id, "confirmed")
    con.commit()

    res = client.post(f"/api/scans/{scan_id}/undo")
    assert res.status_code == 400
    assert "already reviewed" in res.json()["detail"]


def test_erase_then_restore_then_scan_undo_order(con):
    """Store-level stand-in for LIFO: erase restore ≠ scan undo; both work."""
    import scan_store

    first = _persist_one(con, lng=-83.75, lat=42.24)
    second = _persist_one(con, lng=-83.74, lat=42.25)
    first_ids = [m["id"] for m in first["ids"] if m["id"] is not None]
    assert first_ids

    erased = scan_store.erase_in_circle(con, (42.24, -83.75), 300)
    con.commit()
    assert erased["erased"] >= 1
    assert set(first_ids).issubset(set(erased["ids"]))

    # Erase undo path: batch restore to pending (same as decideBatch pending).
    scan_store.set_status_batch(con, erased["ids"], "pending")
    con.commit()
    for det_id in erased["ids"]:
        assert (
            con.execute(
                "SELECT review_status FROM detection WHERE id=%s", (det_id,)
            ).fetchone()["review_status"]
            == "pending"
        )

    # Scan undo reverses only the later scan; earlier restored roofs remain.
    scan_store.undo_scan(con, second["scan_id"])
    con.commit()
    assert (
        con.execute(
            "SELECT COUNT(*) n FROM scanned_area WHERE id=%s", (second["scan_id"],)
        ).fetchone()["n"]
        == 0
    )
    assert (
        con.execute(
            "SELECT COUNT(*) n FROM scanned_area WHERE id=%s", (first["scan_id"],)
        ).fetchone()["n"]
        == 1
    )
    assert (
        con.execute(
            "SELECT COUNT(*) n FROM detection WHERE id = ANY(%s)", (first_ids,)
        ).fetchone()["n"]
        == len(first_ids)
    )


@pytest.fixture()
def client(tmp_db):
    import review_api

    return TestClient(review_api.app)


def test_undo_cannot_delete_history_after_restore(con):
    import scan_store

    out = _persist_one(con)
    det_id = next(m["id"] for m in out["ids"] if m["id"] is not None)
    scan_store.set_status(con, det_id, "confirmed")
    scan_store.set_status(con, det_id, "pending")
    con.commit()
    before = scan_store.detection_history(con, det_id)
    with pytest.raises(ValueError, match="history"):
        scan_store.undo_scan(con, out["scan_id"])
    assert scan_store.detection_history(con, det_id) == before
    assert con.execute("SELECT id FROM detection WHERE id=%s", (det_id,)).fetchone()
