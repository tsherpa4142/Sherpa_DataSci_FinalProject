"""Check confirmed footprints for duplicates.

Merge qualifying high-overlap pairs using the normal audited merge path.
Send ambiguous nearby pairs for an optional image check and save those
suggestions for a reviewer to decide."""
from __future__ import annotations

import json
import sys

import config
import db
import scan_store
from shapely.geometry import shape
from shapely.ops import transform as shp_transform
from shapely.strtree import STRtree
from pyproj import Transformer

import ai_review

CLOSE_CENTROID_M = 6.0  # matches the exploratory analysis threshold


def _to_metric():
    """Project a geographic shape into meter-based coordinates for overlap and distance calculations."""
    return Transformer.from_crs(config.WGS84, config.METRIC_CRS, always_xy=True).transform


def _iou(a, b) -> float:
    """Measure the shared area divided by the combined area of two outlines; zero means no overlap."""
    inter = a.intersection(b).area
    if inter <= 0:
        return 0.0
    return inter / (a.area + b.area - inter)


def find_pairs(con) -> tuple[list[tuple[int, int, float]], list[tuple[int, int, float]]]:
    """Return (near_certain, ambiguous) pairs of confirmed detection ids.

    near_certain: (id_a, id_b, iou) with iou >= config.DEDUP_IOU
    ambiguous: (id_a, id_b, centroid_distance_m) close but below that IoU
    """
    to_metric = _to_metric()
    rows = con.execute(
        f"SELECT id, {db.GEOM_READ} FROM detection WHERE review_status='confirmed'"
    ).fetchall()
    ids = [r["id"] for r in rows]
    geoms_m = [shp_transform(to_metric, shape(json.loads(r["geometry"]))) for r in rows]
    tree = STRtree(geoms_m)

    near_certain: list[tuple[int, int, float]] = []
    ambiguous: list[tuple[int, int, float]] = []
    seen = set()

    for i, g in enumerate(geoms_m):
        for j in tree.query(g, predicate="intersects"):
            j = int(j)
            if j <= i or (i, j) in seen:
                continue
            seen.add((i, j))
            iou = _iou(g, geoms_m[j])
            if iou >= config.DEDUP_IOU:
                near_certain.append((ids[i], ids[j], iou))

    # Ambiguous: close centroids regardless of intersection (catches masks that
    # don't overlap at all but are almost certainly the same roof).
    centroids = [g.centroid for g in geoms_m]
    ctree = STRtree(centroids)
    seen_c = set()
    near_certain_pairs = {(a, b) for a, b, _ in near_certain}
    for i, c in enumerate(centroids):
        for j in ctree.query(c.buffer(CLOSE_CENTROID_M)):
            j = int(j)
            if j <= i or (i, j) in seen_c:
                continue
            seen_c.add((i, j))
            if (ids[i], ids[j]) in near_certain_pairs:
                continue  # already handled in tier 1
            d = c.distance(centroids[j])
            if d < CLOSE_CENTROID_M:
                ambiguous.append((ids[i], ids[j], d))

    return near_certain, ambiguous


def run_tier1(con, pairs: list[tuple[int, int, float]]) -> dict:
    """Auto-merge near-certain duplicates. Re-checks status before each merge
    since an earlier merge in this batch can reject an id involved in a later
    pair (e.g. three mutually-close detections)."""
    merged, skipped, failed = 0, 0, 0
    for id_a, id_b, iou in pairs:
        row_a = con.execute("SELECT review_status FROM detection WHERE id=%s", (id_a,)).fetchone()
        row_b = con.execute("SELECT review_status FROM detection WHERE id=%s", (id_b,)).fetchone()
        if not row_a or not row_b or row_a["review_status"] != "confirmed" or row_b["review_status"] != "confirmed":
            skipped += 1
            continue
        try:
            r = scan_store.merge_detections(con, [id_a, id_b])
            print(f"  merged {id_a}+{id_b} (IoU={iou:.2f}) -> kept #{r['merged_id']}")
            merged += 1
        except ValueError as e:
            print(f"  SKIPPED {id_a}+{id_b} (IoU={iou:.2f}): {e}", file=sys.stderr)
            failed += 1
    return {"merged": merged, "skipped": skipped, "failed": failed}


def _pair_already_checked(con, id_a: int, id_b: int):
    """True when either order of this pair already has a verdict."""
    return con.execute(
        "SELECT 1 FROM ai_duplicate_check WHERE"
        " (detection_id_a=%s AND detection_id_b=%s)"
        " OR (detection_id_a=%s AND detection_id_b=%s)",
        (id_a, id_b, id_b, id_a),
    ).fetchone()


def _store_pair(con, id_a: int, id_b: int, result: dict) -> None:
    """Insert or replace one pair verdict. Order is the caller's order."""
    with con.transaction():
        con.execute(
            "INSERT INTO ai_duplicate_check"
            " (detection_id_a, detection_id_b, verdict, reasoning, model)"
            " VALUES (%s, %s, %s, %s, %s)"
            " ON CONFLICT (detection_id_a, detection_id_b) DO UPDATE SET"
            " verdict = EXCLUDED.verdict, reasoning = EXCLUDED.reasoning,"
            " model = EXCLUDED.model, created_at = now()",
            (id_a, id_b, result["verdict"], result.get("reasoning", ""), ai_review.DEDUP_MODEL),
        )


def run_tier2(con, pairs: list[tuple[int, int, float]]) -> dict:
    """Ask the image model for a same/different opinion on each ambiguous pair. Stores
    the verdict; never merges. Skips pairs already checked (resumable)."""
    try:
        client = ai_review.client()
    except RuntimeError as e:
        print(f"  tier 2 skipped: {e}")
        return {"checked": 0, "skipped_no_key": len(pairs)}

    counts = {"same_building": 0, "different_buildings": 0, "uncertain": 0, "error": 0}
    for id_a, id_b, dist in pairs:
        if _pair_already_checked(con, id_a, id_b):
            continue
        row_a = con.execute(
            f"SELECT {db.GEOM_READ} FROM detection WHERE id=%s", (id_a,)
        ).fetchone()
        row_b = con.execute(
            f"SELECT {db.GEOM_READ} FROM detection WHERE id=%s", (id_b,)
        ).fetchone()
        if not row_a or not row_b:
            continue
        try:
            result = ai_review.classify_duplicate_pair(
                client, json.loads(row_a["geometry"]), json.loads(row_b["geometry"])
            )
            _store_pair(con, id_a, id_b, result)
            counts[result["verdict"]] = counts.get(result["verdict"], 0) + 1
            print(f"  {id_a}+{id_b} ({dist:.1f}m apart) -> {result['verdict']}: {result['reasoning']}")
        except Exception as e:  # noqa: BLE001
            counts["error"] += 1
            print(f"  {id_a}+{id_b} ERROR: {e}", file=sys.stderr)
    return counts


def main() -> None:
    """Command-line entry point. Finds duplicate confirmed outlines and combines geometric cleanup with optional vision advice."""
    con = scan_store.connect()

    print("--- Tier 1: auto-merging near-certain duplicates ---")
    # Loop to a fixed point: a chain of 3+ mutually-overlapping detections
    # (e.g. one roof split into three masks) only fully collapses once earlier
    # merges are reflected in a fresh geometry pass.
    total_t1 = {"merged": 0, "skipped": 0, "failed": 0}
    for round_n in range(1, 6):  # small hard cap so a data anomaly can't loop forever
        near_certain, _ = find_pairs(con)
        if not near_certain:
            break
        print(f" round {round_n}: {len(near_certain)} near-certain pair(s)")
        r = run_tier1(con, near_certain)
        for k in total_t1:
            total_t1[k] += r[k]
        if r["merged"] == 0:
            break  # nothing changed this round — remaining pairs are stuck (failed/skipped)
    print("tier 1 total:", total_t1)

    _, ambiguous = find_pairs(con)
    print(f"\nambiguous close-centroid pairs (<{CLOSE_CENTROID_M}m): {len(ambiguous)}")

    print("\n--- Tier 2: Image check on ambiguous pairs (no auto-merge) ---")
    t2 = run_tier2(con, ambiguous)
    print(t2)

    con.close()
    print(
        "\nTo review tier-2 same_building candidates for manual merge:\n"
        "  SELECT detection_id_a, detection_id_b, reasoning FROM ai_duplicate_check"
        " WHERE verdict='same_building';"
    )


if __name__ == "__main__":
    main()
