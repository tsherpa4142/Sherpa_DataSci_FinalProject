"""Household ids must survive a frame rebuild.

household_id is printed on field sheets and used for sampling. Before this, it
was "position in a list sorted by latitude", so confirming one new building in
the middle of the city renumbered everything after it.
"""
from __future__ import annotations

import pandas as pd


def _frame(rows):
    return pd.DataFrame(
        rows, columns=["source", "candidate_id", "lng", "lat", "stratum_id"]
    )


def test_existing_buildings_keep_their_number_when_one_is_inserted():
    from enumerate_frame import assign_stable_ids

    first = _frame(
        [
            ("confirmed_detection", 10, -83.75, 42.20, "reference"),
            ("confirmed_detection", 20, -83.75, 42.24, "reference"),
        ]
    )
    built, added, removed = assign_stable_ids(first, {})
    assert added == 2
    assert removed == 0
    previous = dict(zip(built["frame_key"], built["household_id"]))

    # A new building sorts between the two existing ones.
    second = _frame(
        [
            ("confirmed_detection", 10, -83.75, 42.20, "reference"),
            ("confirmed_detection", 30, -83.75, 42.22, "reference"),
            ("confirmed_detection", 20, -83.75, 42.24, "reference"),
        ]
    )
    rebuilt, added, removed = assign_stable_ids(second, previous)
    ids = dict(zip(rebuilt["frame_key"], rebuilt["household_id"]))

    assert ids["det:10"] == previous["det:10"]
    assert ids["det:20"] == previous["det:20"]
    assert ids["det:30"] not in previous.values()
    assert added == 1
    assert removed == 0


def test_removed_buildings_are_counted_and_their_numbers_not_reused():
    from enumerate_frame import assign_stable_ids

    first, _, _ = assign_stable_ids(
        _frame(
            [
                ("confirmed_detection", 10, -83.75, 42.20, "reference"),
                ("confirmed_detection", 20, -83.75, 42.24, "reference"),
            ]
        ),
        {},
    )
    previous = dict(zip(first["frame_key"], first["household_id"]))

    rebuilt, added, removed = assign_stable_ids(
        _frame(
            [
                ("confirmed_detection", 10, -83.75, 42.20, "reference"),
                ("confirmed_detection", 40, -83.76, 42.26, "reference"),
            ]
        ),
        previous,
    )
    ids = dict(zip(rebuilt["frame_key"], rebuilt["household_id"]))
    assert removed == 1
    assert added == 1
    # The retired number must not be handed to a different building.
    assert ids["det:40"] != previous["det:20"]


def test_new_neighbors_are_not_numbered_in_latitude_order():
    from enumerate_frame import assign_stable_ids

    class _Reverse:
        def shuffle(self, items):
            items.reverse()

    built, added, removed = assign_stable_ids(
        _frame(
            [
                ("confirmed_detection", 1, -83.75, 42.20, "reference"),
                ("confirmed_detection", 2, -83.75, 42.21, "reference"),
                ("confirmed_detection", 3, -83.75, 42.22, "reference"),
            ]
        ),
        {},
        rng=_Reverse(),
    )
    assert (added, removed) == (3, 0)
    by_lat = list(built.sort_values("lat")["household_id"])
    assert by_lat != sorted(by_lat)


def test_reference_rows_key_off_their_centroid():
    from enumerate_frame import assign_stable_ids

    rows = _frame([("ms_buildings", None, -83.7512345, 42.2487654, "outside_reference")])
    built, _, _ = assign_stable_ids(rows, {})
    assert built["frame_key"].iloc[0] == "ms:-83.7512345,42.2487654"

    previous = dict(zip(built["frame_key"], built["household_id"]))
    again, added, removed = assign_stable_ids(rows, previous)
    assert (added, removed) == (0, 0)
    assert again["household_id"].iloc[0] == previous["ms:-83.7512345,42.2487654"]


def test_frame_rebuild_works_without_a_reference_file(con, tmp_path, monkeypatch):
    import config
    import enumerate_frame
    from helpers import insert_detection, square_poly

    monkeypatch.setattr(config, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(config, "FRONTEND_DATA_DIR", tmp_path / "map-data")
    monkeypatch.setattr(config, "REFERENCE_STRATA_PATH", tmp_path / "strata.geojson")

    detection = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    enumerate_frame.main()

    row = con.execute("SELECT detection_id, source FROM household").fetchone()
    assert row == {"detection_id": detection, "source": "confirmed_detection"}
    assert (config.EXPORT_DIR / "households.geojson").is_file()


def test_owner_shuffle_runs_once_and_rebuild_keeps_ids(con, monkeypatch):
    import geopandas as gpd
    from shapely.geometry import shape
    import enumerate_frame as ef
    from helpers import square_poly

    class Reverse:
        def shuffle(self, items):
            items.reverse()

    frame = gpd.GeoDataFrame(
        {"source": ["ms_buildings"] * 3, "candidate_id": [None] * 3,
         "lng": [-83.75, -83.74, -83.73], "lat": [42.25] * 3,
         "stratum_id": ["reference"] * 3},
        geometry=[shape(square_poly(lng, 42.25)) for lng in [-83.75, -83.74, -83.73]], crs="EPSG:4326",
    )
    original = ef._permute_identity_ids
    monkeypatch.setattr(ef, "_permute_identity_ids", lambda c: original(c, Reverse()))
    # Seed a legacy identity ledger with geographic numbering.
    allocated, _, _ = ef.assign_stable_ids(frame, {}, rng=Reverse())
    for row in allocated.itertuples():
        con.execute("INSERT INTO household_identity VALUES (%s, %s)", (row.frame_key, int(row.household_id)))
    con.commit()
    ef._write_db(frame, 0, 0)
    first = con.execute("SELECT frame_key, household_id FROM household ORDER BY frame_key").fetchall()
    ef._write_db(frame, 0, 0)
    assert con.execute("SELECT frame_key, household_id FROM household ORDER BY frame_key").fetchall() == first
    assert con.execute("SELECT COUNT(*) n FROM frame_build WHERE note=%s", (ef.ID_SHUFFLE_NOTE,)).fetchone()["n"] == 1


def test_restricted_role_cannot_silently_skip_the_numbering_update(con, tmp_db):
    from pathlib import Path
    import pytest
    import enumerate_frame as ef

    role_sql = (Path(__file__).resolve().parents[3] / "db_schema/reviewer_role.sql").read_text().replace(
        "ARRAY['a2_footprints']", f"ARRAY['{tmp_db}']",
    )
    con.execute(role_sql)
    con.execute("INSERT INTO household_identity VALUES ('a', 1), ('b', 2)")
    con.commit()
    with pytest.raises(RuntimeError, match="one-time owner update"):
        with con.transaction():
            con.execute("SET LOCAL ROLE review_app")
            ef._permute_identity_ids(con)
    with con.transaction():
        assert ef.shuffle_existing_household_ids(con)
        after = con.execute("SELECT * FROM household_identity ORDER BY frame_key").fetchall()
        assert not ef.shuffle_existing_household_ids(con)
        assert con.execute("SELECT * FROM household_identity ORDER BY frame_key").fetchall() == after
