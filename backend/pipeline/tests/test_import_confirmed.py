"""Tests for confirmed GeoJSON import (Download JSON shape)."""
from __future__ import annotations

import json

import pytest

from helpers import insert_detection, square_poly


def _export_feature(det_id: int | None, geom: dict, **props):
    g = __import__("shapely.geometry", fromlist=["shape"]).shape(geom)
    return {
        "type": "Feature",
        "geometry": geom,
        "properties": {
            "OBJECTID": props.get("objectid", 1),
            "det_id": det_id,
            "model": props.get("model", "sam3"),
            "confidence": props.get("confidence", 0.9),
            "area_m2": props.get("area_m2", 100.0),
            "compactness": props.get("compactness", 0.7),
            "scan_id": props.get("scan_id"),
            "lng": g.centroid.x,
            "lat": g.centroid.y,
        },
    }


def test_parse_rejects_non_collection():
    import import_confirmed as imp

    with pytest.raises(ValueError, match="FeatureCollection"):
        imp.parse_confirmed_export({"type": "Feature"})


def test_parse_rejects_malformed_feature():
    import import_confirmed as imp

    with pytest.raises(ValueError, match="geometry"):
        imp.parse_confirmed_export(
            {
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "geometry": None, "properties": {}}],
            }
        )


def test_parse_rejects_missing_features_array():
    import import_confirmed as imp

    with pytest.raises(ValueError, match="features"):
        imp.parse_confirmed_export({"type": "FeatureCollection"})


@pytest.mark.parametrize("bad_id", [True, 1.5, float("nan"), 2**63])
def test_import_does_not_truncate_or_overflow_detection_ids(bad_id):
    import import_confirmed as imp

    with pytest.raises(ValueError):
        imp.parse_confirmed_export({"type": "FeatureCollection", "features": [
            _export_feature(bad_id, square_poly(-83.75, 42.24)),
        ]})


def test_import_rejects_nonfinite_metadata():
    import import_confirmed as imp

    with pytest.raises(ValueError):
        imp.parse_confirmed_export({"type": "FeatureCollection", "features": [
            _export_feature(1, square_poly(-83.75, 42.24), confidence=float("inf")),
        ]})


def test_merge_upserts_by_global_det_id(con):
    import import_confirmed as imp

    geom_a = square_poly(-83.75, 42.24)
    geom_b = square_poly(-83.76, 42.25)
    id_a = insert_detection(con, geom=geom_a, status="pending", confidence=0.4)

    fc = {
        "type": "FeatureCollection",
        "features": [
            _export_feature(id_a, geom_b, confidence=0.99),  # update existing
            _export_feature(999001, square_poly(-83.74, 42.23)),  # insert new id
        ],
    }
    rows = imp.parse_confirmed_export(fc)
    result = imp.import_confirmed_detections(con, rows, "merge")
    assert result["updated"] == 1
    assert result["inserted"] == 1

    row = con.execute(
        "SELECT review_status, confidence, lng FROM detection WHERE id=%s", (id_a,)
    ).fetchone()
    assert row["review_status"] == "confirmed"
    assert abs(row["confidence"] - 0.99) < 1e-6

    assert (
        con.execute(
            "SELECT COUNT(*) n FROM detection WHERE id=999001"
        ).fetchone()["n"]
        == 1
    )


def test_overwrite_blocked_without_changing_existing_data(con):
    import import_confirmed as imp
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24))
    scan_store.set_status(con, det_id, "confirmed", actor="tester")
    con.commit()
    before = scan_store.detection_history(con, det_id)
    rows = imp.parse_confirmed_export({
        "type": "FeatureCollection",
        "features": [_export_feature(4242, square_poly(-83.77, 42.26))],
    })
    with pytest.raises(ValueError, match="non-empty"):
        imp.import_confirmed_detections(con, rows, "overwrite")
    assert scan_store.detection_history(con, det_id) == before
    assert con.execute("SELECT COUNT(*) n FROM detection").fetchone()["n"] == 1


def test_overwrite_can_initialize_empty_database(con):
    import import_confirmed as imp

    rows = imp.parse_confirmed_export({
        "type": "FeatureCollection",
        "features": [_export_feature(42, square_poly(-83.77, 42.26))],
    })
    assert imp.import_confirmed_detections(con, rows, "overwrite")["inserted"] == 1
    assert con.execute("SELECT action FROM detection_event").fetchone()["action"] == "import_insert"


def test_merge_import_cannot_resurrect_merge_loser_and_rolls_back(con):
    import import_confirmed as imp
    import scan_store

    a = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    b = insert_detection(con, geom=square_poly(-83.7501, 42.2401), status="confirmed")
    merged = scan_store.merge_detections(con, [a, b])
    con.commit()
    loser = merged["rejected_ids"][0]
    rows = imp.parse_confirmed_export({
        "type": "FeatureCollection",
        "features": [
            _export_feature(4242, square_poly(-83.77, 42.26)),
            _export_feature(loser, square_poly(-83.75, 42.24)),
        ],
    })
    with pytest.raises(ValueError, match="merged into"):
        imp.import_confirmed_detections(con, rows, "merge")
    assert not con.execute("SELECT id FROM detection WHERE id=4242").fetchone()
    assert con.execute("SELECT superseded_by FROM detection WHERE id=%s", (loser,)).fetchone()["superseded_by"] == a


def test_import_retains_previous_geometry_and_metadata(con):
    import import_confirmed as imp
    import scan_store

    original = square_poly(-83.75, 42.24)
    det_id = insert_detection(con, geom=original, status="rejected", confidence=0.4)
    rows = imp.parse_confirmed_export({
        "type": "FeatureCollection",
        "features": [_export_feature(det_id, square_poly(-83.76, 42.25))],
    })
    imp.import_confirmed_detections(con, rows, "merge", actor="tester")
    event = scan_store.detection_history(con, det_id)[-1]
    assert event["actor"] == "tester"
    snapshot = event["payload"]["previous_detection"]
    assert snapshot["review_status"] == "rejected"
    assert snapshot["confidence"] == 0.4
    from shapely.geometry import shape
    assert shape(snapshot["geometry"]).equals_exact(shape(original), 1e-9)


def test_import_mixed_explicit_and_generated_ids_do_not_collide(con):
    import import_confirmed as imp

    rows = imp.parse_confirmed_export({
        "type": "FeatureCollection",
        "features": [
            _export_feature(None, square_poly(-83.76, 42.25)),
            _export_feature(2, square_poly(-83.75, 42.24)),
        ],
    })
    assert imp.import_confirmed_detections(con, rows, "merge")["inserted"] == 2
    assert con.execute("SELECT COUNT(*) n FROM detection").fetchone()["n"] == 2


def test_parse_unwraps_st_makevalid_geometry_collection():
    """A repaired footprint exports as GeometryCollection; import must accept it.

    PostGIS ST_MakeValid (db.GEOM_WRITE) turns a self-intersecting polygon into a
    MultiPolygon plus zero-area LineString slivers wrapped in a
    GeometryCollection. Those rows round-trip out through Download JSON, so
    rejecting them here made an export of a live database unrestorable.
    """
    import import_confirmed as imp

    poly = square_poly(-83.75, 42.24)
    collection = {
        "type": "GeometryCollection",
        "geometries": [
            {"type": "MultiPolygon", "coordinates": [poly["coordinates"]]},
            {"type": "LineString", "coordinates": [[-83.75, 42.24], [-83.749, 42.241]]},
        ],
    }

    rows = imp.parse_confirmed_export(
        {"type": "FeatureCollection", "features": [_export_feature(7, collection)]}
    )

    assert len(rows) == 1
    # The sliver is dropped; only the areal part survives, as a plain Polygon.
    assert json.loads(rows[0]["geometry"])["type"] == "Polygon"
    assert rows[0]["det_id"] == 7


def test_import_does_not_rewind_detection_sequence(con):
    import import_confirmed as imp

    con.execute(
        "SELECT setval(pg_get_serial_sequence('detection', 'id'), 500, true)"
    )
    con.commit()
    rows = imp.parse_confirmed_export({
        "type": "FeatureCollection",
        "features": [_export_feature(10, square_poly(-83.77, 42.26))],
    })
    imp.import_confirmed_detections(con, rows, "merge")
    next_id = insert_detection(con, geom=square_poly(-83.78, 42.27))
    assert next_id > 500


def test_parse_rejects_geometry_collection_without_polygon():
    """A collection of only lines has no building in it — still an error."""
    import import_confirmed as imp

    collection = {
        "type": "GeometryCollection",
        "geometries": [
            {"type": "LineString", "coordinates": [[-83.75, 42.24], [-83.749, 42.241]]}
        ],
    }

    with pytest.raises(ValueError, match="geometry"):
        imp.parse_confirmed_export(
            {"type": "FeatureCollection", "features": [_export_feature(8, collection)]}
        )
