"""Flag confirmed detections for inspection, starting with the lowest scores.

Completed checks are saved so a later run can resume. The script records
its classifications separately from the footprint's review status."""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import ai_review
import scan_store

CONCURRENCY = 6


def _pending_targets(con, limit: int | None) -> list:
    """Confirmed detections with no ai_building_check row yet, lowest confidence first."""
    sql = (
        "SELECT d.id, ST_AsGeoJSON(d.geom) AS geometry, d.confidence FROM detection d"
        " LEFT JOIN ai_building_check c ON c.detection_id = d.id"
        " WHERE d.review_status='confirmed' AND c.detection_id IS NULL"
        " ORDER BY d.confidence ASC NULLS LAST"
    )
    args: list = []
    if limit:
        sql += " LIMIT %s"
        args.append(int(limit))
    return con.execute(sql, args).fetchall()


def _store(con, detection_id: int, result: dict) -> None:
    """Insert or replace one image classification. Uses a real transaction so the row commits."""
    with con.transaction():
        con.execute(
            "INSERT INTO ai_building_check (detection_id, verdict, reasoning, model)"
            " VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (detection_id) DO UPDATE SET"
            " verdict = EXCLUDED.verdict, reasoning = EXCLUDED.reasoning,"
            " model = EXCLUDED.model, created_at = now()",
            (detection_id, result["verdict"], result.get("reasoning", ""), ai_review.TRIAGE_MODEL),
        )


def main() -> None:
    """Command-line entry point. Runs a resumable optional image check to flag suspicious confirmed footprints for inspection."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--limit", type=int, default=None, help="only process the first N (pilot run)")
    args = ap.parse_args()

    con = scan_store.connect()
    targets = _pending_targets(con, args.limit)
    print(f"targets needing an image check: {len(targets)}  (model={ai_review.TRIAGE_MODEL})")
    if not targets:
        con.close()
        return

    client = ai_review.client()

    counts = {"building": 0, "not_building": 0, "uncertain": 0, "error": 0}
    t0 = time.monotonic()

    def work(row):
        geom = json.loads(row["geometry"])
        return row["id"], ai_review.classify_building(client, geom)

    with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        futures = {pool.submit(work, row): row for row in targets}
        for i, fut in enumerate(as_completed(futures), start=1):
            row = futures[fut]
            try:
                det_id, result = fut.result()
                _store(con, det_id, result)
                counts[result["verdict"]] = counts.get(result["verdict"], 0) + 1
                if result["verdict"] == "not_building":
                    print(f"  #{det_id} -> NOT_BUILDING: {result['reasoning']}")
            except Exception as e:  # noqa: BLE001 — one bad image/call must not kill the batch
                counts["error"] += 1
                print(f"  #{row['id']} ERROR: {e}", file=sys.stderr)
            if i % 50 == 0 or i == len(targets):
                elapsed = time.monotonic() - t0
                rate = i / elapsed if elapsed > 0 else 0
                print(
                    f"[{i}/{len(targets)}] building={counts['building']}"
                    f" not_building={counts['not_building']} uncertain={counts['uncertain']}"
                    f" errors={counts['error']}  ({rate:.2f}/s, {elapsed:.0f}s elapsed)"
                )

    con.close()
    print("\nDone.", counts)
    print(
        "Query the flagged-for-review queue with:\n"
        "  SELECT detection_id, verdict, reasoning FROM ai_building_check"
        " WHERE verdict != 'building' ORDER BY verdict;"
    )


if __name__ == "__main__":
    main()
