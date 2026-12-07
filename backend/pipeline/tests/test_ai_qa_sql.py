"""Offline QA must speak Postgres. The scripts used to send SQLite placeholders."""
from __future__ import annotations

import io
import json

from PIL import Image
from shapely.geometry import shape

import ai_review
import ai_triage
import dedup_confirmed
from helpers import insert_detection, square_poly


MULTIPOLY = {
    "type": "MultiPolygon",
    "coordinates": [
        [[[-83.751, 42.241], [-83.749, 42.241], [-83.749, 42.243], [-83.751, 42.243], [-83.751, 42.241]]],
        [[[-83.748, 42.241], [-83.746, 42.241], [-83.746, 42.243], [-83.748, 42.243], [-83.748, 42.241]]],
    ],
}


def test_building_check_stores_and_replaces_a_postgres_row(con):
    low = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed", confidence=0.2)
    high = insert_detection(con, geom=square_poly(-83.74, 42.25), status="confirmed", confidence=0.9)

    pending = ai_triage._pending_targets(con, None)
    assert [row["id"] for row in pending] == [low, high]
    assert json.loads(pending[0]["geometry"])["type"] == "Polygon"

    ai_triage._store(con, low, {"verdict": "not_building", "reasoning": "shadow"})
    # The old `with con:` returned the pooled connection and rolled the insert back.
    stored = con.execute(
        "SELECT verdict, reasoning FROM ai_building_check WHERE detection_id=%s", (low,)
    ).fetchone()
    assert stored["verdict"] == "not_building"
    assert stored["reasoning"] == "shadow"

    ai_triage._store(con, low, {"verdict": "building", "reasoning": "roof"})
    replaced = con.execute(
        "SELECT verdict FROM ai_building_check WHERE detection_id=%s", (low,)
    ).fetchone()
    assert replaced["verdict"] == "building"
    assert [row["id"] for row in ai_triage._pending_targets(con, None)] == [high]
    assert [row["id"] for row in ai_triage._pending_targets(con, 1)] == [high]


def test_duplicate_cleanup_merges_on_postgres_and_records_a_pair(con):
    kept = insert_detection(con, geom=square_poly(-83.76, 42.26), status="confirmed")
    other = insert_detection(con, geom=square_poly(-83.76002, 42.26), status="confirmed")
    insert_detection(con, geom=square_poly(-83.70, 42.30), status="confirmed")

    near, ambiguous = dedup_confirmed.find_pairs(con)
    assert len(near) == 1
    assert set(near[0][:2]) == {kept, other}
    assert near[0][2] >= 0.6
    assert ambiguous == []

    result = dedup_confirmed.run_tier1(con, near)
    assert result["merged"] == 1
    assert result["failed"] == 0
    statuses = {
        row["id"]: row["review_status"]
        for row in con.execute("SELECT id, review_status FROM detection WHERE id IN (%s, %s)", (kept, other))
    }
    assert sorted(statuses.values()) == ["confirmed", "rejected"]

    dedup_confirmed._store_pair(
        con, kept, other, {"verdict": "same_building", "reasoning": "one roof"}
    )
    assert dedup_confirmed._pair_already_checked(con, other, kept)
    dedup_confirmed._store_pair(
        con, kept, other, {"verdict": "different_buildings", "reasoning": "garage"}
    )
    row = con.execute(
        "SELECT verdict, reasoning FROM ai_duplicate_check WHERE detection_id_a=%s AND detection_id_b=%s",
        (kept, other),
    ).fetchone()
    assert row["verdict"] == "different_buildings"
    assert row["reasoning"] == "garage"


def test_outline_rings_include_every_part_of_a_multipolygon(monkeypatch):
    rings = ai_review._outline_rings(shape(MULTIPOLY))
    assert len(rings) == 2

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 10, 10)).save(buf, format="JPEG")
    drawn = {}
    monkeypatch.setattr(ai_review, "_fetch_crop", lambda bbox: buf.getvalue())

    def draw(img, bbox, outline_rings):
        drawn["colors"] = [color for _, color in outline_rings]
        return img

    monkeypatch.setattr(ai_review, "_draw_outline", draw)
    monkeypatch.setattr(ai_review, "_ask", lambda *args, **kwargs: {"verdict": "uncertain", "reasoning": "test"})
    result = ai_review.classify_building(object(), MULTIPOLY)
    assert result["verdict"] == "uncertain"
    assert drawn["colors"] == ["red", "red"]

    monkeypatch.setattr(
        ai_review,
        "_ask",
        lambda *args, **kwargs: {"verdict": "different_buildings", "reasoning": "two roofs"},
    )
    drawn.clear()
    pair = ai_review.classify_duplicate_pair(object(), MULTIPOLY, square_poly(-83.73, 42.24))
    assert pair["verdict"] == "different_buildings"
    assert drawn["colors"] == ["red", "red", "#3388ff"]
