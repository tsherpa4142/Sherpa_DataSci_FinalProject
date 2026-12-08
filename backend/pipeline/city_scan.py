"""Run resumable city scans. A database lease gives each worker one cell.

The commit writes the crop coverage, retained detections and completed cell
state together. City-grid detections enter the export layer as confirmed."""
import uuid

from fastapi import HTTPException
from shapely.geometry import box, mapping
from shapely.ops import transform

import city_geometry as geo
import config
import db
import models
import scan_store


def seed():
    """Insert missing cells for the configured grid size and preserve scan progress."""
    cells = list(geo.scan_cells(geo.boundary()))
    with db.connect() as con, con.transaction():
        con.execute("SELECT pg_advisory_xact_lock(23527406)")
        with con.cursor() as cur:
            cur.executemany(
                "INSERT INTO scan_grid_cell (cell_id, west_m, south_m, size_m, geom) "
                "VALUES (%s, %s, %s, %s, ST_Multi(ST_GeomFromGeoJSON(%s))) ON CONFLICT (cell_id) DO NOTHING",
                [(cell, x, y, size, _json_geom(geom)) for cell, x, y, size, geom in cells],
            )
    return len(cells)


def _json_geom(geom):
    import json
    return json.dumps(mapping(geom))


def claim(cell_id=None, *, rescan=False, excluded=None, bbox=None, gaps_only=False):
    """Lease the next matching cell, or return None when no cell is available."""
    if rescan and not (cell_id or gaps_only):
        raise ValueError("A rescan requires an explicit cell ID.")
    # Skip locked cells so another worker can claim work immediately. An
    # expired lease can be reclaimed after an interrupted scan.
    lease = uuid.uuid4()
    viewport = list(bbox) if bbox is not None else [None] * 4
    with db.connect() as con, con.transaction():
        return con.execute(
            """WITH selected AS (
                SELECT cell_id FROM scan_grid_cell
                WHERE size_m = %(size)s
                  AND (%(id)s::text IS NULL OR cell_id = %(id)s)
                  AND NOT (cell_id = ANY(%(excluded)s::text[]))
                  AND (%(west)s::float8 IS NULL OR ST_Intersects(geom,
                       ST_MakeEnvelope(%(west)s, %(south)s, %(east)s, %(north)s, 4326)))
                  AND (NOT %(gaps)s OR EXISTS (
                      SELECT 1 FROM baseline_footprint b
                      WHERE ST_Intersects(b.geom, scan_grid_cell.geom)
                      AND NOT EXISTS (
                          SELECT FROM detection d WHERE d.review_status IN ('pending', 'confirmed')
                          AND ST_Intersects(b.geom, d.geom)
                          AND (ST_Covers(d.geom, ST_PointOnSurface(b.geom))
                            OR ST_Area(ST_Intersection(d.geom,b.geom)) >= 0.3 * ST_Area(b.geom)))))

                  AND (state IN ('unscanned', 'failed')
                       OR (state = 'running' AND started_at < now() - interval '45 minutes')
                       OR (%(rescan)s AND state IN ('scanned', 'rescanned')))
                ORDER BY CASE state WHEN 'unscanned' THEN 0 ELSE 1 END, cell_id
                FOR UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE scan_grid_cell cell SET state='running', lease=%(lease)s,
                started_at=now(), last_error=NULL, updated_at=now()
            FROM selected WHERE cell.cell_id=selected.cell_id
            RETURNING cell.cell_id, cell.west_m, cell.south_m, cell.size_m, cell.lease""",
            {"id": cell_id, "size": config.GRID_CELL_M, "lease": lease, "rescan": rescan, "excluded": excluded or [],
             "west": viewport[0], "south": viewport[1], "east": viewport[2], "north": viewport[3],
             "gaps": gaps_only},
        ).fetchone()


def finish(cell, *, model_name="sam3", prepared=None):
    """Process a leased cell and commit detections and coverage in one transaction."""
    lease = cell["lease"]
    try:
        from review_api import ScanIn, _run_model
        from imagery import fetch_scan_image

        x, y, size = cell["west_m"], cell["south_m"], cell["size_m"]
        owner = (x, y, x + size, y + size)
        # Padding gives the model context across cell edges. The original
        # square still determines coverage and which cell owns each detection.
        size_pad = config.GRID_CONTEXT_M
        padded = box(x - size_pad, y - size_pad, x + size + size_pad, y + size + size_pad)
        city = geo.boundary()
        coverage = transform(geo.TO_WGS, box(*owner)).intersection(city)
        bounds, dimensions = geo.imagery_window(transform(geo.TO_WGS, padded).bounds)
        version = models.model_version(model_name)
        if not version:
            raise RuntimeError("Set the configured model version before scanning city cells.")
        if prepared is None:
            tile = models.Tile(image=fetch_scan_image(bounds, dimensions), bbox=bounds, size=dimensions)
            prepared = _run_model(model_name, tile, ScanIn(bbox=list(bounds), model=model_name))["features"]
        features = list(geo.clip_features(prepared, city, owner))
        with db.connect() as con, con.transaction():
            # Inference runs outside the transaction. Recheck the lease under
            # lock before persisting output in case a worker reclaimed it.
            held = con.execute(
                "SELECT 1 FROM scan_grid_cell WHERE cell_id=%s AND state='running' AND lease=%s FOR UPDATE",
                (cell["cell_id"], lease),
            ).fetchone()
            if held is None:
                raise RuntimeError("The cell lease changed before scan completion.")
            result = scan_store.persist_scan(
                con, model=model_name, bbox=bounds, center=None, radius_m=None, features=features,
                coverage_geometry=coverage, model_version=version, cell_id=cell["cell_id"],
                default_status="confirmed",
            )
            con.execute(
                """UPDATE scan_grid_cell SET state=CASE WHEN scan_count=0 THEN 'scanned' ELSE 'rescanned' END,
                   scan_count=scan_count+1, completed_at=now(), updated_at=now(), lease=NULL
                   WHERE cell_id=%s AND lease=%s""",
                (cell["cell_id"], lease),
            )
        return {"cell_id": cell["cell_id"], "scan_id": result["scan_id"], "counts": result["counts"]}
    except (Exception, KeyboardInterrupt) as exc:
        message = exc.detail if isinstance(exc, HTTPException) else str(exc)
        try:
            with db.connect() as con, con.transaction():
                con.execute(
                    """UPDATE scan_grid_cell SET state='failed', lease=NULL, updated_at=now(), last_error=%s
                       WHERE cell_id=%s AND lease=%s""",
                    (str(message).splitlines()[0][:300] if message else type(exc).__name__, cell["cell_id"], lease),
                )
        except Exception:
            pass  # a timed-out lease is recoverable if the database is unavailable
        raise


def consecutive_failure_streak(streak: int, *, failed: bool, limit: int = 3) -> tuple[int, bool]:
    """Return the updated failure streak and whether a scan should stop.

    A successful cell resets the streak. Stopping after `limit` failures in a
    row keeps a dead model from marking every remaining city cell failed.
    """
    if not failed:
        return 0, False
    streak += 1
    return streak, streak >= limit


def scan_remaining(*, model_name="sam3", on_cell=None, stop_after_consecutive_failures=3):
    """Scan every unscanned or failed city cell, one at a time.

    Each cell is claimed, sent through SAM 3, and saved before the next starts.
    ``on_cell`` is called when a cell starts and again when it finishes, so a
    long run can report progress without waiting for the last cell.
    """
    scanned = failed = consecutive = 0
    while True:
        cell = claim()
        if cell is None:
            break
        if on_cell is not None:
            on_cell({
                "cell_id": cell["cell_id"],
                "phase": "running",
                "scanned_this_run": scanned,
                "failed_this_run": failed,
            })
        try:
            result = finish(cell, model_name=model_name)
        except Exception as exc:
            failed += 1
            consecutive, stop = consecutive_failure_streak(
                consecutive, failed=True, limit=stop_after_consecutive_failures,
            )
            if on_cell is not None:
                on_cell({
                    "cell_id": cell["cell_id"],
                    "phase": "failed",
                    "error": str(getattr(exc, "detail", exc)).splitlines()[0][:300],
                    "scanned_this_run": scanned,
                    "failed_this_run": failed,
                })
            if stop:
                break
            continue
        scanned += 1
        consecutive = 0
        if on_cell is not None:
            on_cell({
                **result,
                "phase": "saved",
                "scanned_this_run": scanned,
                "failed_this_run": failed,
            })
    return {"scanned_this_run": scanned, "failed_this_run": failed}


def progress(con):
    """Summarize coverage for the configured grid size, including empty completed cells."""
    row = con.execute(
        """SELECT count(*) AS total, count(*) FILTER (WHERE scan_count > 0) AS scanned,
                  count(*) FILTER (WHERE state='running') AS running,
                  count(*) FILTER (WHERE state='failed') AS failed,
                  md5(string_agg(cell_id || ':' || state || ':' || scan_count::text, ',' ORDER BY cell_id)) AS revision
           FROM scan_grid_cell WHERE size_m = %s""",
        (config.GRID_CELL_M,),
    ).fetchone()
    return {**row, "size_m": config.GRID_CELL_M,
            "percent": round(100 * row["scanned"] / row["total"], 2) if row["total"] else 0}
