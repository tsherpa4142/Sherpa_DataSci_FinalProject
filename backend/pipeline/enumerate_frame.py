"""Build the sampling frame from detections, reference footprints and reviewed candidates.

Match overlapping sources before assigning stable identifiers. The household
table and its exports describe footprint-based sampling units. Occupancy
cannot be inferred from a roof outline."""
from __future__ import annotations

import json
import random
import shutil

import geopandas as gpd
import pandas as pd
from shapely import from_geojson
from shapely.geometry import shape
from shapely.ops import transform as shp_transform
from shapely.strtree import STRtree
from pyproj import Transformer

import config
import db

# Prefer confirmed outlines when a reference polygon overlaps them.
REFERENCE_OVERLAP_IOU = 0.15
# Written once on frame_build. The first rebuild after this change permutes
# existing household numbers so three neighboring houses are not 100, 101, 102.
# Later rebuilds see the note and keep every number that was already issued.
ID_SHUFFLE_NOTE = "household ids shuffled"
# Column names the study asked for in the sampling CSV. frame_key and source
# stay at the end so a later rebuild can still be joined to an older file.
CSV_HEADERS = [
    "house id",
    "Strata",
    "Latitude",
    "Longitude",
    "additional community review",
    "frame_key",
    "source",
]


def _confirmed_candidates() -> gpd.GeoDataFrame:
    """Legacy Phase-3 confirmed candidates (usually empty after the live-scan migration)."""
    con = db.connect()
    try:
        rows = con.execute(
            f"SELECT c.id, ST_AsGeoJSON(c.geom) AS geometry,"
            f" {db.GEOM_READ_EDITED} FROM candidate c"
            " JOIN review r ON r.candidate_id = c.id WHERE r.status = 'confirmed'"
        ).fetchall()
    finally:
        con.close()
    geoms, ids = [], []
    for r in rows:
        raw = r["edited_geometry"] or r["geometry"]
        geoms.append(from_geojson(raw))
        ids.append(str(r["id"]))
    gdf = gpd.GeoDataFrame({"candidate_id": ids}, geometry=geoms, crs=config.WGS84)
    gdf["source"] = "confirmed_candidate"
    return gdf


def _confirmed_detections() -> gpd.GeoDataFrame:
    """Live-scan detections a human marked confirmed — primary frame source."""
    con = db.connect()
    try:
        rows = con.execute(
            f"SELECT id, {db.GEOM_READ} FROM detection WHERE review_status = 'confirmed'"
        ).fetchall()
    finally:
        con.close()
    geoms, ids = [], []
    for r in rows:
        geoms.append(shape(json.loads(r["geometry"])))
        ids.append(str(r["id"]))
    gdf = gpd.GeoDataFrame({"candidate_id": ids}, geometry=geoms, crs=config.WGS84)
    gdf["source"] = "confirmed_detection"
    return gdf


def _iou(a, b) -> float:
    """Measure the shared area divided by the combined area of two outlines; zero means no overlap."""
    inter = a.intersection(b).area
    if inter <= 0:
        return 0.0
    return inter / (a.area + b.area - inter)


def _reference_without_confirmed(reference: gpd.GeoDataFrame, confirmed: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Keep reference outlines with no substantial overlap with a confirmed footprint."""
    if reference.empty or confirmed.empty:
        return reference.copy()
    to_metric = Transformer.from_crs(config.WGS84, config.METRIC_CRS, always_xy=True).transform
    conf_m = [shp_transform(to_metric, g) for g in confirmed.geometry]
    tree = STRtree(conf_m)
    keep = []
    for geom in reference.geometry:
        gm = shp_transform(to_metric, geom)
        hits = tree.query(gm)
        overlaps = False
        for j in hits:
            other = conf_m[int(j)]
            if gm.centroid.within(other) or other.centroid.within(gm) or _iou(gm, other) >= REFERENCE_OVERLAP_IOU:
                overlaps = True
                break
        keep.append(not overlaps)
    return reference.loc[keep].copy()


def main() -> None:
    """CLI entry: build and export the stratified household sampling frame."""
    reference_path = config.REFERENCE_DIR / config.REFERENCE_FOOTPRINT_FILENAME
    reference = (
        gpd.read_file(reference_path)[["geometry"]].copy()
        if reference_path.is_file()
        else gpd.GeoDataFrame(geometry=[], crs=config.WGS84)
    )
    # Keep the stored source code so existing sampling frames retain their identities.
    reference["source"] = "ms_buildings"
    reference["candidate_id"] = None

    detections = _confirmed_detections()
    candidates = _confirmed_candidates()
    confirmed = gpd.GeoDataFrame(
        pd.concat(
            [detections, candidates],
            ignore_index=True,
        ),
        crs=config.WGS84,
    ) if (len(detections) or len(candidates)) else gpd.GeoDataFrame(
        columns=["geometry", "candidate_id", "source"], geometry="geometry", crs=config.WGS84
    )

    reference_keep = _reference_without_confirmed(reference, confirmed)
    print(
        f"confirmed detections: {len(detections):,} | "
        f"legacy candidates: {len(candidates):,} | "
        f"Reference outlines kept: {len(reference_keep):,} / {len(reference):,}"
    )

    parts = []
    if len(confirmed):
        parts.append(confirmed[["geometry", "source", "candidate_id"]])
    if len(reference_keep):
        parts.append(reference_keep[["geometry", "source", "candidate_id"]])
    if not parts:
        raise ValueError("Confirm a detection or load a reference layer before rebuilding the frame.")
    frame = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs=config.WGS84)

    cent = frame.to_crs(config.METRIC_CRS).geometry.centroid.to_crs(config.WGS84)
    frame["lng"] = cent.x
    frame["lat"] = cent.y

    reference_path = config.REFERENCE_STRATA_PATH
    if reference_path.exists():
        reference = gpd.read_file(reference_path)
        reference_union = reference.geometry.union_all()
        in_reference = gpd.GeoSeries(cent, crs=config.WGS84).within(reference_union)
        frame["stratum_id"] = ["reference" if v else "outside_reference" for v in in_reference]
    else:
        frame["stratum_id"] = "outside_reference"

    frame = frame.sort_values(["stratum_id", "lat", "lng"]).reset_index(drop=True)
    frame, added, removed = assign_stable_ids(frame, _previous_frame_ids())
    print(f"Frame ids: {added:,} new, {removed:,} dropped from previous build")

    print("Frame by stratum:")
    for stratum, n in frame["stratum_id"].value_counts().items():
        print(f"  {stratum}: {n:,}")
    print(f"  TOTAL: {len(frame):,}")
    print("Frame by source:")
    for source, n in frame["source"].value_counts().items():
        print(f"  {source}: {n:,}")

    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    _write_db(frame, added, removed)

    import areas

    area = areas.current_area()
    reviewed = _reviewed_cells()
    export = household_export_frame(frame, reviewed, area)
    geojson_out = config.EXPORT_DIR / "households.geojson"
    export.to_file(geojson_out, driver="GeoJSON")
    csv_out = config.EXPORT_DIR / "households.csv"
    export.drop(columns="geometry").to_csv(csv_out, index=False)
    config.FRONTEND_DATA_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy(geojson_out, config.FRONTEND_DATA_DIR / "households.geojson")
    shutil.copy(csv_out, config.FRONTEND_DATA_DIR / "households.csv")
    print(f"Wrote {geojson_out}, {csv_out} (copied to frontend/public/data/)")


def _frame_key(source: str, candidate_id, lng: float, lat: float) -> str:
    """Durable identity for a frame row, independent of enumeration order.

    Why: ``household_id`` used to be "position in a list sorted by stratum, then
    latitude". Confirming one new building in the middle of the city shifted
    every id after it, so a household number printed on a field sheet pointed at
    a different house after the next rebuild. The key below describes *what the
    row is*, so ids can be carried forward instead of reassigned.

    Reference-only rows use rounded centroid coordinates to keep their keys
    stable across successive frame builds.
    """
    if source == "confirmed_detection" and not pd.isna(candidate_id):
        return f"det:{int(candidate_id)}"
    if source == "confirmed_candidate" and not pd.isna(candidate_id):
        return f"cand:{candidate_id}"
    return f"ms:{lng:.7f},{lat:.7f}"


def assign_stable_ids(
    frame: gpd.GeoDataFrame,
    previous: dict[str, int],
    rng: random.Random | None = None,
) -> tuple[gpd.GeoDataFrame, int, int]:
    """Attach ``frame_key`` and a household_id that survives rebuilds.

    Inputs: the newly built frame, and ``{frame_key: household_id}`` from the
    previous build.
    Returns: ``(frame, added, removed)`` — the frame with ``frame_key`` and
    ``household_id`` columns, how many rows are new, and how many previous rows
    are gone. Rows keep their old number. A batch of new buildings shares the
    next unused numbers, in random order, so neighbors added together are not
    numbered from west to east or south to north. A retired number is never
    given to a different building.
    """
    rng = rng or random.Random()
    keys = [
        _frame_key(row.source, row.candidate_id, float(row.lng), float(row.lat))
        for row in frame.itertuples()
    ]
    frame = frame.copy()
    frame["frame_key"] = keys
    # Two rows resolving to one key would be duplicate geometry in the frame.
    frame = frame.drop_duplicates(subset="frame_key", keep="first").reset_index(drop=True)

    new_keys = [key for key in frame["frame_key"] if key not in previous]
    start = max(previous.values(), default=0) + 1
    fresh = list(range(start, start + len(new_keys)))
    rng.shuffle(fresh)
    assigned = dict(zip(new_keys, fresh))
    frame["household_id"] = [
        previous[key] if key in previous else assigned[key] for key in frame["frame_key"]
    ]
    removed = len(set(previous) - set(frame["frame_key"]))
    return frame, len(new_keys), removed


def _permute_identity_ids(con, rng: random.Random | None = None) -> None:
    """Give the current buildings a random permutation of the numbers they already hold.

    Numbers go negative first because household_id is unique: assigning 5 to a
    row that still holds 5 would fail before the old 5 moved away.
    """
    rng = rng or random.Random()
    rows = con.execute(
        "SELECT frame_key, household_id FROM household_identity ORDER BY frame_key"
    ).fetchall()
    if len(rows) < 2:
        return
    keys = [r["frame_key"] for r in rows]
    nums = [int(r["household_id"]) for r in rows]
    rng.shuffle(nums)
    with con.cursor() as cur:
        cur.executemany(
            "UPDATE household_identity SET household_id = %s WHERE frame_key = %s",
            [(-(i + 1), key) for i, key in enumerate(keys)],
        )
        if cur.rowcount != len(keys):
            raise RuntimeError(
                "Household numbering requires a one-time owner update. Maintainer: run "
                "npm run db:review-updates -- --apply --shuffle-household-ids, then rebuild again."
            )
        cur.executemany(
            "UPDATE household_identity SET household_id = %s WHERE frame_key = %s",
            list(zip(nums, keys)),
        )


def _apply_one_time_id_shuffle(con, frame: gpd.GeoDataFrame, previous: dict[str, int]) -> str | None:
    """Permute household numbers once, then copy those numbers onto ``frame``.

    Returns the frame_build note when this call performed the shuffle, otherwise
    None. A second rebuild must not shuffle again: field sheets and the sampling
    file would otherwise point at different houses.
    """
    fresh = [
        (row.frame_key, int(row.household_id))
        for row in frame.itertuples()
        if row.frame_key not in previous
    ]
    if fresh:
        with con.cursor() as cur:
            cur.executemany(
                "INSERT INTO household_identity(frame_key, household_id) VALUES (%s,%s)"
                " ON CONFLICT (frame_key) DO NOTHING",
                fresh,
            )
    already = con.execute(
        "SELECT 1 FROM frame_build WHERE note = %s LIMIT 1", (ID_SHUFFLE_NOTE,)
    ).fetchone()
    if already is not None:
        return None
    _permute_identity_ids(con)
    remapped = {
        r["frame_key"]: int(r["household_id"])
        for r in con.execute("SELECT frame_key, household_id FROM household_identity").fetchall()
    }
    frame["household_id"] = [remapped[key] for key in frame["frame_key"]]
    return ID_SHUFFLE_NOTE


def shuffle_existing_household_ids(con) -> bool:
    """Owner-only, one-time numbering update for installations using restricted review_app."""
    con.execute("LOCK TABLE household, household_identity IN EXCLUSIVE MODE")
    con.execute(
        "INSERT INTO household_identity(frame_key, household_id)"
        " SELECT COALESCE(frame_key, 'legacy:' || household_id::text), household_id"
        " FROM household ON CONFLICT DO NOTHING"
    )
    previous = {
        row["frame_key"]: int(row["household_id"])
        for row in con.execute("SELECT frame_key, household_id FROM household_identity").fetchall()
    }
    frame = pd.DataFrame(list(previous.items()), columns=["frame_key", "household_id"])
    if _apply_one_time_id_shuffle(con, frame, previous) is None:
        return False
    con.execute("UPDATE household SET household_id = -household_id")
    con.execute(
        "UPDATE household h SET household_id = i.household_id FROM household_identity i"
        " WHERE i.frame_key = COALESCE(h.frame_key, 'legacy:' || (-h.household_id)::text)"
    )
    by_source = {
        row["source"]: int(row["n"])
        for row in con.execute("SELECT source, COUNT(*) n FROM household GROUP BY source").fetchall()
    }
    con.execute(
        "INSERT INTO frame_build(total_rows, added_rows, removed_rows, by_source, note)"
        " VALUES (%s, 0, 0, %s, %s)",
        (sum(by_source.values()), json.dumps(by_source), ID_SHUFFLE_NOTE),
    )
    return True


def _household_records(frame: gpd.GeoDataFrame) -> list[tuple]:
    return [
        (
            int(row.household_id), row.stratum_id, row.source,
            None if row.source == "confirmed_detection" or pd.isna(row.candidate_id)
            else str(row.candidate_id),
            int(row.candidate_id)
            if row.source == "confirmed_detection" and not pd.isna(row.candidate_id) else None,
            row.frame_key, json.dumps(shape(row.geometry).__geo_interface__),
            float(row.lng), float(row.lat),
        )
        for row in frame.itertuples()
    ]


def additional_community_review(
    lng: float,
    lat: float,
    reviewed_cells: set[str],
    *,
    aoi: tuple[float, float, float, float],
    cell_m: float,
    overlap: float,
) -> str:
    """``yes`` only when this building's centroid sits in a light-blue cell.

    A yellow "needs community review" cell is still ``no``. The answer is read
    at export time, so marking a cell reviewed does not renumber its houses.
    """
    import grid_cells as gc

    cell_id = gc.cell_id_at(float(lng), float(lat), aoi=aoi, cell_m=cell_m, overlap=overlap)
    return "yes" if cell_id and cell_id in reviewed_cells else "no"


def household_export_frame(frame: gpd.GeoDataFrame, reviewed_cells: set[str], area) -> gpd.GeoDataFrame:
    """Study columns for the sampling file.

    Latitude and Longitude are text with six decimal places so a spreadsheet
    does not have to guess the precision. Strata is the reference / non-reference tag.
    """
    out = frame.copy()
    out["house id"] = out["household_id"]
    out["Strata"] = out["stratum_id"]
    out["Latitude"] = [f"{float(v):.6f}" for v in out["lat"]]
    out["Longitude"] = [f"{float(v):.6f}" for v in out["lng"]]
    out["additional community review"] = [
        additional_community_review(
            row.lng, row.lat, reviewed_cells,
            aoi=area.bbox, cell_m=area.grid_review_cell_m, overlap=area.grid_review_overlap,
        )
        for row in out.itertuples()
    ]
    return gpd.GeoDataFrame(out[CSV_HEADERS + ["geometry"]], geometry="geometry", crs=frame.crs)


def _reviewed_cells() -> set[str]:
    con = db.connect()
    try:
        return {
            r["cell_id"]
            for r in con.execute(
                "SELECT cell_id FROM grid_community_review WHERE status = 'reviewed'"
            ).fetchall()
        }
    finally:
        con.close()


def _previous_frame_ids() -> dict[str, int]:
    """Read ``{frame_key: household_id}`` from the last build (empty on first run)."""
    con = db.connect()
    try:
        return {
            r["frame_key"]: int(r["household_id"])
            for r in con.execute(
                "SELECT frame_key, household_id FROM household WHERE frame_key IS NOT NULL"
            ).fetchall()
        }
    finally:
        con.close()


def _write_db(frame: gpd.GeoDataFrame, added: int, removed: int) -> None:
    """Replace the active frame atomically, without ever recycling retired IDs."""
    # Allocate IDs while holding the write lock, not from an earlier snapshot.
    # Two simultaneous rebuilds must not assign one number to different roofs.
    with db.connect() as con:
        with con.transaction():
            if con.execute(
                "SELECT to_regclass(format('%I.household_identity', current_schema())) AS name"
            ).fetchone()["name"] is None:
                raise RuntimeError("Apply the data-safety schema migration before rebuilding the frame.")
            con.execute("LOCK TABLE household, household_identity IN EXCLUSIVE MODE")
            con.execute(
                "INSERT INTO household_identity(frame_key, household_id)"
                " SELECT COALESCE(frame_key, 'legacy:' || household_id::text), household_id"
                " FROM household ON CONFLICT DO NOTHING"
            )
            previous = {
                r["frame_key"]: int(r["household_id"])
                for r in con.execute("SELECT frame_key, household_id FROM household_identity").fetchall()
            }
            active = {
                r["frame_key"] for r in con.execute("SELECT frame_key FROM household").fetchall()
            }
            allocated, _, _ = assign_stable_ids(frame, previous)
            # main() exports this same frame after the commit, so synchronize its IDs.
            frame["frame_key"] = allocated["frame_key"].to_numpy()
            frame["household_id"] = allocated["household_id"].to_numpy()
            keys = set(frame["frame_key"])
            added, removed = len(keys - active), len(active - keys)
            note = _apply_one_time_id_shuffle(con, frame, previous)
            records = _household_records(frame)
            by_source: dict[str, int] = {}
            for rec in records:
                by_source[rec[2]] = by_source.get(rec[2], 0) + 1
            with con.cursor() as cur:
                con.execute("DELETE FROM household")
                cur.executemany(
                    f"INSERT INTO household(household_id, stratum_id, source, candidate_id,"
                    f" detection_id, frame_key, geom, lng, lat)"
                    f" VALUES (%s,%s,%s,%s,%s,%s,{db.GEOM_WRITE},%s,%s)", records,
                )
            con.execute(
                "INSERT INTO frame_build(total_rows, added_rows, removed_rows, by_source, note)"
                " VALUES (%s,%s,%s,%s,%s)",
                (len(records), added, removed, json.dumps(by_source), note),
            )


if __name__ == "__main__":
    main()
