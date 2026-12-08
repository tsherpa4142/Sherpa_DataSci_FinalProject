"""Scan selected cells or resume the Ann Arbor city grid.

Use --samples for three locations or --all-city for the full grid. The CLI
limits cell starts per minute and prints progress as JSON."""
import argparse
import json
import time

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from load_settings import ROOT
import city_geometry as geo
import city_scan
import config
import db

SAMPLES = {"campus": (42.2768, -83.7382), "downtown": (42.2809, -83.7485), "residential": (42.2770, -83.7552)}


def sample_cells():
    """Map example locations to the same grid IDs used by the database."""
    size = config.GRID_CELL_M
    for lat, lon in SAMPLES.values():
        x, y = geo.TO_METRIC(lon, lat)
        yield f"{size}m-{int(y // size)}-{int(x // size)}"


def main():
    """Scan the selected cells at the configured rate and print progress as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--seed-only", action="store_true")
    scope.add_argument("--samples", action="store_true")
    scope.add_argument("--baseline-gaps", action="store_true", help="Scan cells where baseline footprints lack detections")
    scope.add_argument("--all-city", action="store_true", help="Approve running the entire city")
    scope.add_argument("--cell", action="append", help="A grid cell ID; repeat to select multiple cells")
    parser.add_argument("--model", default="sam3", choices=["sam3", "sampolybuild"])
    parser.add_argument("--rescan", action="store_true")
    parser.add_argument("--batch-size", type=int, default=20)
    parser.add_argument("--rate-limit", type=float, default=6, help="Maximum cell starts per minute")
    parser.add_argument("--limit", type=int, help="Stop after this many claimed cells")
    args = parser.parse_args()
    if args.rate_limit <= 0 or args.batch_size <= 0 or (args.limit is not None and args.limit <= 0):
        parser.error("Rate limit, batch size and limit must be positive.")
    if args.baseline_gaps and args.limit is None:
        parser.error("Set an explicit --limit for gap scans.")
    if args.rescan and not (args.cell or args.samples or args.baseline_gaps):
        parser.error("Rescans need explicit cells or the three sample cells.")
    total = city_scan.seed()
    print(json.dumps({"city_cells": total}), flush=True)
    if args.seed_only:
        return 0
    choose_next = args.all_city or args.baseline_gaps
    cells = iter(sample_cells() if args.samples else (args.cell or []))
    skipped = []
    count = failures = consecutive = 0
    next_start = 0.0
    while args.limit is None or count < args.limit:
        cell_id = None if choose_next else next(cells, None)
        if not choose_next and not cell_id:
            break
        # Use a monotonic clock so a system clock adjustment cannot change
        # the spacing of requests to the imagery service.
        time.sleep(max(0, next_start - time.monotonic()))
        cell = city_scan.claim(cell_id, rescan=args.rescan, excluded=skipped, gaps_only=args.baseline_gaps)
        if cell is None:
            if choose_next:
                break
            print(json.dumps({"cell_id": cell_id, "status": "already scanned or unavailable"}), flush=True)
            continue
        next_start = time.monotonic() + 60 / args.rate_limit
        count += 1
        try:
            print(json.dumps(city_scan.finish(cell, model_name=args.model)), flush=True)
            consecutive = 0
            if args.baseline_gaps:
                skipped.append(cell["cell_id"])
        except Exception as exc:
            failures += 1
            consecutive, stop = city_scan.consecutive_failure_streak(consecutive, failed=True)
            skipped.append(cell["cell_id"])
            detail = getattr(exc, "detail", "Cell failed; inspect last_error in scan_grid_cell.")
            print(json.dumps({"cell_id": cell["cell_id"], "error": detail}), flush=True)
            if stop:
                print(json.dumps({
                    "stopped": "consecutive cell failures",
                    "consecutive_failures": consecutive,
                    "failed_this_run": failures,
                }), flush=True)
                break
        if count % args.batch_size == 0:
            with db.connect() as conn:
                print(json.dumps({"progress": city_scan.progress(conn)}), flush=True)
    with db.connect() as conn:
        print(json.dumps({"progress": city_scan.progress(conn), "failed_this_run": failures}), flush=True)
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
