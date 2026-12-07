"""Store scan coverage, footprint geometries and edits in PostGIS.

The batch scanner and map API share the same shape filters, duplicate
checks and event log. Coordinates are stored in WGS 84 and measured in UTM."""
from __future__ import annotations

import json
import math
import threading
import zlib

import psycopg
from pyproj import Transformer
from shapely.geometry import Point, box, mapping, shape
from shapely.ops import transform as _shp_transform
from shapely.strtree import STRtree

import areas
import config
import db

# Allowed review states for a detection row. Exported for API validation and stats bucketing.
REVIEW_STATUSES = ("pending", "confirmed", "rejected")

# Coordinate transformers: WGS84 (degrees, what we store) ↔ each area's metric CRS
# (meters, for area/IoU). Built lazily per area and cached, not fixed at import
# time like a single-area app can get away with — ann_arbor and Ann Arbor need
# different UTM zones (EPSG:32617 vs EPSG:32617), and this module is now
# imported once for every area, not once for one fixed place.
_transformer_cache: dict[str, tuple] = {}


def _transformers() -> tuple:
    """(to_metric, to_wgs84) transform functions for the current request's area."""
    area = areas.current_area()
    cached = _transformer_cache.get(area.slug)
    if cached is None:
        to_metric = Transformer.from_crs(config.WGS84, area.metric_crs, always_xy=True).transform
        to_wgs84 = Transformer.from_crs(area.metric_crs, config.WGS84, always_xy=True).transform
        cached = (to_metric, to_wgs84)
        _transformer_cache[area.slug] = cached
    return cached


def _to_metric(x: float, y: float) -> tuple[float, float]:
    """Convert a lng/lat pair into metres for this area.

    Use the study area's metric projection before computing size or distance.
    """
    return _transformers()[0](x, y)


def _to_wgs84(x: float, y: float) -> tuple[float, float]:
    """Convert metres back into lng/lat for storage and for the map.

    The inverse of :func:`_to_metric`: measure in metres, but store and draw in
    the degrees every mapping tool expects.
    """
    return _transformers()[1](x, y)


def connect() -> psycopg.Connection:
    """Open a connection to the shared review database.

    Why: Every API handler needs a connection with dict-like row access.
    When used: At the start of a request or script that reads/writes scan data.
    Returns: An open ``psycopg.Connection`` (row_factory=dict_row).
    Side effects: None — the schema is applied once via
    ``db_schema/migrations/`` (applied by ``scripts/database/migrate_database.py`` on first boot),
    not on every connect the way SQLite's per-process bootstrap used to work.
    """
    return db.connect()


# --- Metrics ----------------------------------------------------------------

def metrics(geom_wgs) -> tuple[float, float]:
    """Measure a footprint's size and how "building-like" its shape is.

    Why: Real buildings have plausible area and tend to be compact polygons; long thin
    slivers or huge blobs are often fields, roads, or model errors.
    Inputs: A shapely geometry in WGS84 (typically a building polygon).
    Returns: ``(area_m2, compactness)`` where compactness is Polsby–Popper
    (1.0 = circle, lower = more elongated or irregular).
    Side effects: None (pure geometry math).
    """
    g = _shp_transform(_to_metric, geom_wgs)
    area = g.area
    perim = g.length
    # Polsby–Popper: circle = 1.0; skinny or jagged shapes score lower.
    compact = 4.0 * math.pi * area / (perim * perim) if perim > 0 else 0.0
    return area, compact


def _auto_filter_reason(area_m2: float, compactness: float, tagged_reason: str | None) -> str | None:
    """Decide whether a detection should be auto-skipped before it hits the review queue.

    Why: Humans should not waste time on obvious non-buildings or tiles already ruled
    out upstream (vegetation, outside scan circle).
    Inputs: Precomputed area and compactness; optional ``filter_reason`` from the scanner.
    Returns: A short reason string (e.g. ``too_small``, ``vegetation``) or ``None`` if
    the detection should be stored for review.
    Side effects: None.
    """
    if tagged_reason:  # vegetation / open_field / outside_circle, tagged at scan time
        return tagged_reason
    if area_m2 < config.MIN_BUILDING_AREA_M2:
        return "too_small"
    if area_m2 > config.MAX_BUILDING_AREA_M2:
        return "too_large"  # paddock / bare lot / whole-field blob
    if compactness < config.MIN_COMPACTNESS:
        return "not_compact"
    return None


# --- Persist a scan -----------------------------------------------------------

def _repair_polygon(geom):
    """Coerce a detection outline into a single valid Polygon, or give up.

    Why: Model masks and hand-drawn shapes both arrive self-intersecting often
    enough to matter. An invalid polygon reports meaningless area and perimeter,
    so every downstream number — auto-filter thresholds, IoU dedup, the exported
    area column — is quietly wrong. ``buffer(0)`` is shapely's standard repair.
    Returns: A valid, non-empty ``Polygon``, or ``None`` if nothing usable
    survives (caller should skip the feature rather than store garbage).

    Note the order: repair first, then check the type. ``buffer(0)`` on an
    invalid polygon commonly yields a MultiPolygon, so testing the type first
    would reject shapes that are perfectly fixable.
    """
    if not geom.is_valid:
        geom = geom.buffer(0)
    if geom.geom_type == "MultiPolygon":
        if geom.is_empty:
            return None
        geom = max(geom.geoms, key=lambda g: g.area)
    if geom.geom_type != "Polygon" or geom.is_empty or not geom.is_valid:
        return None
    return geom


def _iou(a, b) -> float:
    """Intersection-over-union of two footprints in metric (meter) coordinates.

    Why: Two masks on the same roof overlap heavily; IoU quantifies "same building"
    for deduplication during ``persist_scan``.
    Inputs: Two shapely geometries already projected to metric CRS.
    Returns: Float in [0, 1]; 0 means no overlap.
    Side effects: None.
    """
    inter = a.intersection(b).area
    if inter <= 0:
        return 0.0
    return inter / (a.area + b.area - inter)


def persist_scan(
    con: psycopg.Connection,
    *,
    model: str,
    bbox: tuple[float, float, float, float],
    center: tuple[float, float] | None,  # (lat, lng)
    radius_m: float | None,
    features: list[dict],
    default_status: str = "pending",
    allow_redetect: bool = False,
    actor: str = "scan",
    coverage_geometry=None,
    cell_id: str | None = None,
    model_version: str | None = None,
) -> dict:
    """Save one scan patch and its building candidates, applying filters and dedup.

    Why: After a model runs on imagery, we need one atomic write of "what area was
    scanned" plus only the detections worth a human's attention—without cluttering
    the database with duplicates or junk.
    When used: Called by the scan API when a tile or circle scan completes.
    Inputs:
        ``con`` — database connection; ``model`` — detector name; ``bbox`` — search
        bounds (min_lng, min_lat, max_lng, max_lat); optional ``center``/``radius_m``
        for square scan footprints; ``features`` — GeoJSON-like detection list;
        ``default_status`` — usually ``pending``, sometimes ``confirmed``;
        ``allow_redetect`` — re-surface roofs a reviewer explicitly rejected.
    Returns: ``{scan_id, ids, counts}`` — per-feature outcomes and aggregate counts
    (pending, confirmed, skipped, by_reason). Skipped items are not stored.
    Side effects: Inserts one ``scanned_area`` row and zero or more ``detection`` rows
    in a single transaction, each with a ``scan_insert`` event. Within-scan dedup
    prevents double inserts.

    Rejections are not all equal. A roof someone *erased* stays re-detectable —
    erasing means "that scan output was junk", and a re-scan of the same ground
    must be able to find the building again. A roof someone *reviewed and
    rejected* does not come back on the next scan; silently resurrecting it made
    the same false positive reappear in the queue over and over, and there was no
    way to tell a fresh detection from a resurrected one. Pass
    ``allow_redetect=True`` to override.
    """
    if default_status not in ("pending", "confirmed"):
        raise ValueError(f"default_status must be pending or confirmed, got {default_status!r}")
    # The scan footprint: the square (center ± radius) if we have one, else the bbox.
    if coverage_geometry is not None:
        scan_geom = coverage_geometry
    elif center and radius_m:
        clat, clng = center
        center_m = _shp_transform(_to_metric, shape({"type": "Point", "coordinates": [clng, clat]}))
        square_m = box(
            center_m.x - radius_m, center_m.y - radius_m, center_m.x + radius_m, center_m.y + radius_m
        )
        scan_geom = _shp_transform(_to_wgs84, square_m)
    else:
        scan_geom = box(*bbox)

    # Anything already detected nearby — re-scan should only add roofs we never saw.
    # Rejected rows are included only when a human judged them (a `reject` event);
    # erased rows deliberately stay re-detectable. See the docstring.
    bbox_args = (bbox[0] - 0.01, bbox[2] + 0.01, bbox[1] - 0.01, bbox[3] + 0.01)

    counts = {"pending": 0, "confirmed": 0, "skipped": 0, "by_reason": {}}
    ids: list[dict] = []
    # Rows this scan just inserted. Kept separate from `existing` so the STRtree
    # built above stays valid for the whole scan instead of being rebuilt after
    # every insert (which made a dense scan quadratic).
    inserted_this_scan: list[dict] = []

    with con.transaction():  # one transaction for the whole scan
        # Different, overlapping bboxes can contain the same roof. A bbox-keyed
        # lock missed that case; serialize persistence per schema instead.
        # Model inference still runs in parallel, outside this short transaction.
        lock_key = zlib.crc32(
            f"scan-persist:{config.DATABASE_SCHEMA or areas.current_area().schema or 'public'}".encode()
        ) & 0x7FFFFFFF
        con.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key,))

        rows = con.execute(
            f"SELECT id, {db.GEOM_READ}, model, confidence, review_status FROM detection"
            " WHERE review_status IN ('pending','confirmed')"
            "   AND lng BETWEEN %s AND %s AND lat BETWEEN %s AND %s"
            " FOR UPDATE",
            bbox_args,
        ).fetchall()
        existing = [
            {
                "id": r["id"],
                "geom": _shp_transform(_to_metric, shape(json.loads(r["geometry"]))),
                "model": r["model"],
                "confidence": r["confidence"] or 0.0,
                "status": r["review_status"],
            }
            for r in rows
        ]
        # Separate list so a hit here reports `human_rejected` instead of the
        # misleading `already_found`, and so the guard can be switched off wholesale.
        # Any rejected row that was not an erase stays non-redetectable: keyboard
        # rejects, Automated revalidation rejects, and merge losers all share
        # review_status='rejected' with a non-erase filter_reason (or NULL).
        # Erase uses filter_reason='erased_by_reviewer' and stays redetectable.
        human_rejected: list[dict] = []
        if not allow_redetect:
            rejected_rows = con.execute(
                f"SELECT d.id, {db.GEOM_READ} FROM detection d"
                " WHERE d.review_status='rejected'"
                "   AND d.lng BETWEEN %s AND %s AND d.lat BETWEEN %s AND %s"
                "   AND COALESCE(d.filter_reason, '') <> 'erased_by_reviewer'"
                " FOR UPDATE",
                bbox_args,
            ).fetchall()
            human_rejected = [
                {
                    "id": r["id"],
                    "geom": _shp_transform(_to_metric, shape(json.loads(r["geometry"]))),
                }
                for r in rejected_rows
            ]
        tree = STRtree([e["geom"] for e in existing]) if existing else None
        rejected_tree = (
            STRtree([e["geom"] for e in human_rejected]) if human_rejected else None
        )

        cur = con.execute(
            "INSERT INTO scanned_area(geom, model, center_lat, center_lng, radius_m, cell_id, model_version)"
            f" VALUES ({db.GEOM_WRITE},%s,%s,%s,%s,%s,%s) RETURNING id",
            (
                json.dumps(mapping(scan_geom)),
                model,
                center[0] if center else None,
                center[1] if center else None,
                radius_m,
                cell_id,
                model_version,
            ),
        )
        scan_id = cur.fetchone()["id"]

        for f in features:
            props = f.get("properties", {})
            det_model = str(props.get("model") or model)
            confidence = props.get("confidence")
            # Repair before measuring: a self-intersecting mask reports nonsense
            # area and compactness, so an invalid polygon could be auto-filtered
            # for the wrong reason (or slip through one). Same buffer(0) path as
            # the hand-painted insert, so both entry points behave identically.
            geom = _repair_polygon(shape(f["geometry"]))
            if geom is None:
                ids.append(
                    {
                        "id": None,
                        "status": "skipped",
                        "filter_reason": "invalid_geometry",
                        "area_m2": 0.0,
                        "compactness": 0.0,
                        "lng": None,
                        "lat": None,
                    }
                )
                counts["skipped"] += 1
                counts["by_reason"]["invalid_geometry"] = (
                    counts["by_reason"].get("invalid_geometry", 0) + 1
                )
                continue
            area_m2, compact = metrics(geom)
            reason = _auto_filter_reason(area_m2, compact, props.get("filter_reason"))

            # A roof a reviewer already judged not-a-building must not silently
            # return to the queue on the next scan of the same ground.
            if reason is None and rejected_tree is not None:
                geom_m = _shp_transform(_to_metric, geom)
                for j in rejected_tree.query(geom_m, predicate="intersects"):
                    other = human_rejected[int(j)]["geom"]
                    if _iou(geom_m, other) >= config.DEDUP_IOU or other.contains(
                        geom_m.representative_point()
                    ):
                        reason = "human_rejected"
                        break

            # Skip roofs we already have (any status). Re-scan = new buildings only.
            if reason is None and (existing or inserted_this_scan):
                geom_m = _shp_transform(_to_metric, geom)
                hits = tree.query(geom_m, predicate="intersects") if tree is not None else []
                for j in hits:
                    e = existing[int(j)]
                    if _iou(geom_m, e["geom"]) >= config.DEDUP_IOU:
                        reason = "already_found"
                        break
                # Also catch near-misses where centroid lands inside an existing footprint
                # (IoU can be low when SAM draws a much smaller/larger mask on the same roof).
                if reason is None and tree is not None:
                    pt = geom_m.representative_point()
                    for j in tree.query(pt, predicate="within"):
                        reason = "already_found"
                        break
                    if reason is None:
                        for j in tree.query(geom_m, predicate="intersects"):
                            e = existing[int(j)]
                            if geom_m.contains(e["geom"].representative_point()):
                                reason = "already_found"
                                break
                elif reason is None:
                    for e in existing:
                        if e["geom"].contains(geom_m.representative_point()) or geom_m.contains(
                            e["geom"].representative_point()
                        ):
                            reason = "already_found"
                            break
                # Rows inserted earlier in this same scan are not in `tree` (rebuilding
                # it per insert was O(n^2)); check them directly so two masks on one
                # roof within a single scan still dedupe.
                if reason is None and inserted_this_scan:
                    pt = geom_m.representative_point()
                    for e in inserted_this_scan:
                        if (
                            _iou(geom_m, e["geom"]) >= config.DEDUP_IOU
                            or e["geom"].contains(pt)
                            or geom_m.contains(e["geom"].representative_point())
                        ):
                            reason = "already_found"
                            break

            lng_c, lat_c = geom.centroid.x, geom.centroid.y
            if reason:
                ids.append(
                    {
                        "id": None,
                        "status": "skipped",
                        "filter_reason": reason,
                        "area_m2": round(area_m2, 1),
                        "compactness": round(compact, 3),
                        "lng": round(lng_c, 7),
                        "lat": round(lat_c, 7),
                    }
                )
                counts["skipped"] += 1
                counts["by_reason"][reason] = counts["by_reason"].get(reason, 0) + 1
                continue

            status = default_status
            reviewed_at = "now()" if status == "confirmed" else "NULL"
            cur = con.execute(
                f"INSERT INTO detection(geom, lng, lat, model, confidence, area_m2,"
                f" compactness, scan_id, review_status, filter_reason, model_version, reviewed_at)"
                f" VALUES ({db.GEOM_WRITE},%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,{reviewed_at})"
                " RETURNING id",
                (
                    json.dumps(mapping(geom)),
                    lng_c,
                    lat_c,
                    det_model,
                    confidence,
                    round(area_m2, 1),
                    round(compact, 3),
                    scan_id,
                    status,
                    None,
                    model_version,
                ),
            )
            det_id = cur.fetchone()["id"]
            record_event(
                con,
                det_id,
                "scan_insert",
                to_status=status,
                actor=actor,
                payload={"scan_id": scan_id, "model": det_model, "confidence": confidence},
            )
            ids.append(
                {
                    "id": det_id,
                    "status": status,
                    "filter_reason": None,
                    "area_m2": round(area_m2, 1),
                    "compactness": round(compact, 3),
                    "lng": round(lng_c, 7),
                    "lat": round(lat_c, 7),
                }
            )
            counts[status] += 1
            # So later features in this same scan also skip this roof.
            inserted_this_scan.append(
                {
                    "id": det_id,
                    "geom": _shp_transform(_to_metric, geom),
                    "model": det_model,
                    "confidence": confidence or 0.0,
                    "status": status,
                }
            )

    return {"scan_id": scan_id, "ids": ids, "counts": counts}


# --- Audit trail ---------------------------------------------------------------

# Who is credited when a caller does not say. Interactive API routes are humans;
# batch scripts pass their own name so a bulk auto-reject is distinguishable from
# a reviewer's judgement.
DEFAULT_ACTOR = "human"


def record_event(
    con: psycopg.Connection,
    detection_id: int,
    action: str,
    *,
    from_status: str | None = None,
    to_status: str | None = None,
    reason: str | None = None,
    actor: str = DEFAULT_ACTOR,
    payload: dict | None = None,
) -> int:
    """Append one immutable line to a detection's history.

    Why: ``review_status`` only says where a footprint ended up. When a building
    disappears from the frame, the questions that matter are who removed it, when,
    why, and what its outline was — none of which the row itself can answer.
    Inputs: The detection id, a short ``action`` verb, and optional context. The
    ``payload`` dict is stored as JSON (prior geometry, merged ids, scores…).
    Side effects: Inserts into ``detection_event``. Never updates or deletes.

    Callers are expected to already be inside a transaction; this does not commit.
    """
    row = con.execute(
        "INSERT INTO detection_event(detection_id, action, from_status, to_status,"
        " reason, actor, payload) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (
            int(detection_id),
            action,
            from_status,
            to_status,
            reason,
            actor,
            json.dumps(payload) if payload is not None else None,
        ),
    ).fetchone()
    return int(row["id"])


def _event_row(r) -> dict:
    """Normalize a detection_event DB row for JSON responses."""
    return {
        "id": r["id"],
        "detection_id": r["detection_id"] if "detection_id" in r.keys() else None,
        "action": r["action"],
        "from_status": r["from_status"],
        "to_status": r["to_status"],
        "reason": r["reason"],
        "actor": r["actor"],
        "payload": r["payload"] if r["payload"] else None,
        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
    }


def detection_history(con: psycopg.Connection, detection_id: int) -> list[dict]:
    """Read a detection's full audit trail, oldest first.

    Why: Powers "what happened to this building?" in the review UI and any
    after-the-fact investigation of a bad batch run.
    """
    rows = con.execute(
        "SELECT id, detection_id, action, from_status, to_status, reason, actor,"
        " payload, created_at"
        " FROM detection_event WHERE detection_id=%s ORDER BY id",
        (int(detection_id),),
    ).fetchall()
    return [_event_row(r) for r in rows]


def recent_detection_events(
    con: psycopg.Connection,
    *,
    limit: int = 100,
    action: str | None = None,
) -> list[dict]:
    """Newest detection_event rows in PostGIS (newest first).

    Why: Database page activity feed — collaborators sharing one project need a
    global "who changed what" view, not only per-building history.
    """
    limit = max(1, min(int(limit), 500))
    if action:
        rows = con.execute(
            "SELECT id, detection_id, action, from_status, to_status, reason, actor,"
            " payload, created_at"
            " FROM detection_event WHERE action=%s"
            " ORDER BY id DESC LIMIT %s",
            (action, limit),
        ).fetchall()
    else:
        rows = con.execute(
            "SELECT id, detection_id, action, from_status, to_status, reason, actor,"
            " payload, created_at"
            " FROM detection_event ORDER BY id DESC LIMIT %s",
            (limit,),
        ).fetchall()
    return [_event_row(r) for r in rows]


# --- Review actions -----------------------------------------------------------

def set_status(
    con: psycopg.Connection,
    det_id: int,
    status: str,
    *,
    reason: str | None = None,
    actor: str = DEFAULT_ACTOR,
) -> dict:
    """Change one detection's review state (confirm, reject, or restore to pending).

    Why: Reviewers need to record decisions per building; restore lets them undo a
    mistaken reject without re-running the model.
    Inputs: Database connection, detection id, target status in ``REVIEW_STATUSES``.
    Returns: ``{id, status, previous}`` for UI feedback.
    Side effects: Updates ``review_status`` and ``reviewed_at``; clearing to ``pending``
    also clears ``filter_reason``. Merged-away rows cannot be restored. Appends a
    ``detection_event`` so the change is attributable after the fact.
    Raises: ``KeyError`` if the id is missing; ``ValueError`` if the row was
    absorbed by a merge (``superseded_by`` set) and the caller tries to confirm
    or otherwise change it — that would resurrect a duplicate roof on the map.
    """
    if status not in REVIEW_STATUSES:
        raise ValueError(f"status must be one of {sorted(REVIEW_STATUSES)}")
    reviewed = "now()" if status in ("confirmed", "rejected") else "NULL"
    with con.transaction():
        row = con.execute(
            "SELECT review_status, superseded_by FROM detection WHERE id=%s FOR UPDATE",
            (det_id,),
        ).fetchone()
        if row is None:
            raise KeyError(det_id)
        previous = row["review_status"]
        if row["superseded_by"] is not None:
            raise ValueError(
                f"detection {det_id} was merged into {row['superseded_by']} "
                "and cannot be restored independently; act on the surviving building"
            )
        con.execute(
            f"UPDATE detection SET review_status=%s, reviewed_at={reviewed},"
            " filter_reason=CASE WHEN %s IN ('pending','confirmed') THEN NULL ELSE filter_reason END,"
            " superseded_by=CASE WHEN %s='pending' THEN NULL ELSE superseded_by END"
            " WHERE id=%s",
            (status, status, status, det_id),
        )
        action = {"confirmed": "confirm", "rejected": "reject"}.get(status, "restore")
        record_event(
            con,
            det_id,
            action,
            from_status=previous,
            to_status=status,
            reason=reason,
            actor=actor,
        )
    return {"id": det_id, "status": status, "previous": previous}


def reject_with_reasons(
    con: psycopg.Connection,
    pairs: list[tuple[int, str]],
    *,
    actor: str = "revalidate",
) -> dict:
    """Reject confirmed detections and store the filter reason on each row.

    Why: Batch city revalidation needs an audit trail (vegetation / open_field / …)
    when auto-cleaning false positives that were previously confirmed.
    Inputs: ``(detection_id, reason)`` pairs.
    Returns: ``{rejected: int, by_reason: {reason: count}}`` for rows actually updated.
    Side effects: Sets ``review_status='rejected'``, ``filter_reason``, ``reviewed_at``
    and appends a ``revalidate_reject`` event per row.

    Grouped by reason so a thousand-row revalidation is a handful of statements
    rather than a thousand round trips.
    """
    if not pairs:
        return {"rejected": 0, "by_reason": {}}

    grouped: dict[str, list[int]] = {}
    for det_id, reason in pairs:
        grouped.setdefault(reason, []).append(int(det_id))

    by_reason: dict[str, int] = {}
    rejected = 0
    with con.transaction():
        for reason, ids in grouped.items():
            q = db.placeholders(len(ids))
            # Lock rows so a concurrent merge/confirm cannot race the UPDATE.
            # Skip merge losers (superseded_by) — they are already rejected stock.
            changed = [
                int(r["id"])
                for r in con.execute(
                    f"SELECT id FROM detection WHERE id IN ({q})"
                    " AND review_status='confirmed' AND superseded_by IS NULL"
                    " FOR UPDATE",
                    ids,
                ).fetchall()
            ]
            if not changed:
                continue
            cq = db.placeholders(len(changed))
            con.execute(
                f"UPDATE detection SET review_status='rejected', filter_reason=%s,"
                f" reviewed_at=now() WHERE id IN ({cq})",
                [reason, *changed],
            )
            with con.cursor() as cur:
                cur.executemany(
                    "INSERT INTO detection_event(detection_id, action, from_status,"
                    " to_status, reason, actor) VALUES (%s,'revalidate_reject','confirmed',"
                    "'rejected',%s,%s)",
                    [(i, reason, actor) for i in changed],
                )
            rejected += len(changed)
            by_reason[reason] = by_reason.get(reason, 0) + len(changed)
    return {"rejected": rejected, "by_reason": by_reason}


def set_status_batch(
    con: psycopg.Connection,
    det_ids: list[int],
    status: str,
    *,
    action: str | None = None,
    reason: str | None = None,
    actor: str = DEFAULT_ACTOR,
) -> int:
    """Apply the same review status to many detections at once.

    Why: Bulk confirm/reject/erase is faster than one SQL update per id.
    Inputs: Connection, list of detection ids, target status. ``action`` overrides
    the event verb (``erase`` rather than ``reject``, say) and ``reason`` is stored
    on the row so a bulk removal is never silent.
    Returns: Number of rows updated.
    Side effects: Updates status/``reviewed_at``, sets ``filter_reason`` when a
    reason is given, clears it on restore-to-pending, and appends one event per row.
    """
    if not det_ids:
        return 0
    if status not in REVIEW_STATUSES:
        raise ValueError(f"status must be one of {sorted(REVIEW_STATUSES)}")
    reviewed = "now()" if status in ("confirmed", "rejected") else "NULL"
    q = db.placeholders(len(det_ids))
    verb = action or {"confirmed": "confirm", "rejected": "reject"}.get(status, "restore")
    with con.transaction():
        rows = con.execute(
            f"SELECT id, review_status, superseded_by FROM detection"
            f" WHERE id IN ({q}) FOR UPDATE",
            det_ids,
        ).fetchall()
        before = {int(r["id"]): r["review_status"] for r in rows}
        unique_ids = list(dict.fromkeys(int(i) for i in det_ids))
        missing = [i for i in unique_ids if i not in before]
        if missing:
            raise ValueError(
                "unknown detection ids: "
                + ", ".join(str(i) for i in missing[:12])
                + ("…" if len(missing) > 12 else "")
            )
        blocked = [int(r["id"]) for r in rows if r["superseded_by"] is not None]
        if blocked:
            raise ValueError(
                "cannot change merged (superseded) detections: "
                + ", ".join(str(i) for i in blocked[:12])
                + ("…" if len(blocked) > 12 else "")
            )
        if reason is not None:
            cur = con.execute(
                f"UPDATE detection SET review_status=%s, reviewed_at={reviewed},"
                f" filter_reason=%s WHERE id IN ({q})",
                [status, reason, *det_ids],
            )
        else:
            cur = con.execute(
                f"UPDATE detection SET review_status=%s, reviewed_at={reviewed},"
                " filter_reason=CASE WHEN %s IN ('pending','confirmed') THEN NULL ELSE filter_reason END,"
                " superseded_by=CASE WHEN %s='pending' THEN NULL ELSE superseded_by END"
                f" WHERE id IN ({q})",
                [status, status, status, *det_ids],
            )
        with con.cursor() as ecur:
            ecur.executemany(
                "INSERT INTO detection_event(detection_id, action, from_status, to_status,"
                " reason, actor) VALUES (%s,%s,%s,%s,%s,%s)",
                [
                    (i, verb, before.get(int(i)), status, reason, actor)
                    for i in det_ids
                    if int(i) in before
                ],
            )
    return cur.rowcount


def erase_in_circle(
    con: psycopg.Connection,
    center: tuple[float, float],
    radius_m: float,
    *,
    actor: str = DEFAULT_ACTOR,
) -> dict:
    """Soft-delete all detections inside a scan square (used when clearing a bad run).

    Why: If a scan area produced garbage, reviewers can wipe those buildings without
    deleting scan history or losing the ability to restore individual rows later.
    Inputs: ``center`` as ``(lat, lng)``, ``radius_m`` half-width of the square in meters
    (matches how scan footprints are stored).
    Returns: ``{erased: count, ids: [...]}``.
    Side effects: Sets matching pending/confirmed rows to ``rejected`` via
    ``set_status_batch`` with reason ``erased_by_reviewer``; does not remove rows
    from the database. Recorded as ``erase`` rather than ``reject`` so a later
    re-scan of the same ground can still surface these buildings — an erase means
    "this scan output was junk", not "this is not a building".
    """
    if not math.isfinite(radius_m) or radius_m <= 0:
        raise ValueError("radius_m must be positive")
    clat, clng = center
    if not (math.isfinite(clat) and math.isfinite(clng) and -90 < clat < 90 and -180 <= clng <= 180):
        raise ValueError("center must contain finite WGS84 latitude/longitude")
    # Degrees bbox pad for the prefilter (slightly larger than the square).
    m_per_deg_lat = 111_320.0
    m_per_deg_lng = 111_320.0 * math.cos(math.radians(clat))
    pad = 1.15
    dlat = (radius_m * pad) / m_per_deg_lat
    dlng = (radius_m * pad) / m_per_deg_lng
    center_m = _shp_transform(_to_metric, Point(clng, clat))
    square_m = box(
        center_m.x - radius_m, center_m.y - radius_m, center_m.x + radius_m, center_m.y + radius_m
    )
    # One transaction: lock candidates then reject so a concurrent scan/insert
    # cannot leave footprints inside a square that just reported as erased.
    with con.transaction():
        rows = con.execute(
            "SELECT id, lng, lat FROM detection"
            " WHERE review_status IN ('pending','confirmed')"
            "   AND lng BETWEEN %s AND %s AND lat BETWEEN %s AND %s"
            " FOR UPDATE",
            (clng - dlng, clng + dlng, clat - dlat, clat + dlat),
        ).fetchall()
        erase_ids = [
            int(r["id"])
            for r in rows
            if square_m.contains(_shp_transform(_to_metric, Point(r["lng"], r["lat"])))
        ]
        return erase_detections(con, erase_ids, actor=actor)


def erase_detections(con, det_ids: list[int], *, actor: str = DEFAULT_ACTOR) -> dict:
    """Soft-delete selected roofs, returning exact history tokens for safe Undo."""
    unique = sorted(set(det_ids))
    events = []
    with con.transaction():
        rows = con.execute(
            "SELECT id, review_status, filter_reason, superseded_by, reviewed_at"
            " FROM detection WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (unique,),
        ).fetchall()
        if len(rows) != len(unique):
            raise ValueError("Unknown detection ids")
        for row in rows:
            if row["superseded_by"] is not None or row["review_status"] not in ("pending", "confirmed"):
                raise ValueError("Only pending or confirmed, unmerged buildings can be erased")
        con.execute(
            "UPDATE detection SET review_status='rejected', reviewed_at=now(),"
            " filter_reason='erased_by_reviewer' WHERE id=ANY(%s)", (unique,),
        )
        # executemany pipelines the audit writes, avoiding a network round trip
        # for every roof when a reviewer erases a dense square on a remote host.
        if rows:
            with con.cursor() as cur:
                cur.executemany(
                    "INSERT INTO detection_event(detection_id, action, from_status, to_status,"
                    " reason, actor, payload) VALUES (%s,'erase',%s,'rejected',"
                    " 'erased_by_reviewer',%s,%s) RETURNING id",
                    [(row["id"], row["review_status"], actor, json.dumps({
                        "previous_filter_reason": row["filter_reason"],
                        "previous_reviewed_at": row["reviewed_at"].isoformat() if row["reviewed_at"] else None,
                    })) for row in rows], returning=True,
                )
                for _ in rows:
                    events.append(int(cur.fetchone()["id"]))
                    cur.nextset()
    return {"erased": len(unique), "ids": unique, "event_ids": events}


def undo_erase(con, event_ids: list[int], *, actor: str = DEFAULT_ACTOR) -> dict:
    """Restore the exact erased statuses, but never overwrite a newer review."""
    unique = sorted(set(event_ids))
    with con.transaction():
        rows = con.execute(
            "SELECT d.id, d.review_status, d.superseded_by FROM detection d WHERE d.id IN"
            " (SELECT detection_id FROM detection_event WHERE id=ANY(%s))"
            " ORDER BY d.id FOR UPDATE", (unique,),
        ).fetchall()
        events = con.execute(
            "SELECT * FROM detection_event WHERE id=ANY(%s) ORDER BY id", (unique,),
        ).fetchall()
        if not unique or len(events) != len(unique) or len(rows) != len(events):
            raise ValueError("Undo needs one valid erase event per building")
        current = {row["id"]: row for row in rows}
        latest = {
            row["detection_id"]: row["id"] for row in con.execute(
                "SELECT detection_id, MAX(id) AS id FROM detection_event"
                " WHERE detection_id=ANY(%s) GROUP BY detection_id", (list(current),),
            ).fetchall()
        }
        for event in events:
            row = current[event["detection_id"]]
            last_id = latest[row["id"]]
            if (event["action"] != "erase" or event["from_status"] not in ("pending", "confirmed")
                    or event["id"] != last_id or row["review_status"] != "rejected"
                    or row["superseded_by"] is not None):
                raise ValueError("Undo blocked: a building changed after this erase; refresh and review it")
        with con.cursor() as cur:
            cur.executemany(
                "UPDATE detection SET review_status=%s, filter_reason=%s, reviewed_at=%s WHERE id=%s",
                [(event["from_status"], (event["payload"] or {}).get("previous_filter_reason"),
                  (event["payload"] or {}).get("previous_reviewed_at"), event["detection_id"])
                 for event in events],
            )
            cur.executemany(
                "INSERT INTO detection_event(detection_id, action, from_status, to_status, actor, payload)"
                " VALUES (%s,'undo_erase','rejected',%s,%s,%s)",
                [(event["detection_id"], event["from_status"], actor,
                  json.dumps({"undone_event_id": event["id"]})) for event in events],
            )
    return {"restored": len(events), "ids": [e["detection_id"] for e in events]}


def undo_scan(
    con: psycopg.Connection, scan_id: int, *, actor: str = DEFAULT_ACTOR
) -> dict:
    """Remove one scan footprint and its untouched machine detections (map Undo).

    Why: Reviewers sometimes scan the wrong square; undoing deletes that scan's
    untouched buildings and coverage polygon so ``% scanned`` matches pre-scan
    state — without touching buildings changed by later review or edits.
    Inputs: ``scan_id`` of a ``scanned_area`` row; ``actor`` reserved for auth
    parity with other mutating helpers (no audit row is written because the
    detections and their events are removed).
    Returns: ``{scan_id, removed_detections, removed_scanned_area: True}``.
    Side effects: In one transaction, refuses if any detection for this scan is
    neither pending nor initially auto-confirmed, or has any history beyond its
    initial ``scan_insert``;
    deletes only those untouched machine suggestions and their insertion events
    (FK has no ``ON DELETE CASCADE``); deletes the ``scanned_area`` row; clears
    per-area coverage / missing memo caches so the next stats read recomputes.
    """
    _ = actor  # accepted for call-site parity with erase/set_status; unused here
    sid = int(scan_id)
    with con.transaction():
        scan_row = con.execute(
            "SELECT id, cell_id FROM scanned_area WHERE id=%s FOR UPDATE", (sid,)
        ).fetchone()
        if scan_row is None:
            raise KeyError(f"unknown scan_id {sid}")

        rows = con.execute(
            "SELECT id, review_status FROM detection WHERE scan_id=%s FOR UPDATE",
            (sid,),
        ).fetchall()
        confirmed_ids = [int(r["id"]) for r in rows if r["review_status"] == "confirmed"]
        auto_confirmed_ids = set()
        if confirmed_ids:
            placeholders = db.placeholders(len(confirmed_ids))
            auto_confirmed_ids = {
                int(event["detection_id"])
                for event in con.execute(
                    f"SELECT detection_id FROM detection_event WHERE detection_id IN ({placeholders})"
                    " AND action='scan_insert' AND to_status='confirmed'",
                    confirmed_ids,
                ).fetchall()
            }
        if any(
            r["review_status"] != "pending" and int(r["id"]) not in auto_confirmed_ids
            for r in rows
        ):
            raise ValueError(
                "Undo scan blocked — some buildings were already reviewed."
            )

        det_ids = [int(r["id"]) for r in rows]
        if det_ids:
            placeholders = db.placeholders(len(det_ids))
            history = con.execute(
                f"SELECT 1 FROM detection_event WHERE detection_id IN ({placeholders})"
                " AND action <> 'scan_insert' LIMIT 1",
                det_ids,
            ).fetchone()
            if history:
                raise ValueError("Undo scan blocked — buildings have review or edit history.")
            # Only the initial machine-generated insertion event can be removed.
            # Any human decision, merge or import above permanently blocks undo.
            con.execute(
                f"DELETE FROM detection_event WHERE detection_id IN ({placeholders})"
                " AND action='scan_insert'", det_ids,
            )
            con.execute(
                f"DELETE FROM detection WHERE id IN ({placeholders})",
                det_ids,
            )

        if scan_row["cell_id"] is not None:
            # Batch leases cover state and detections together. Only ordinary map
            # scans support Undo; use an explicit rescan for a batch cell.
            raise ValueError("City grid scans retain their scan record. Use a targeted rescan.")
        con.execute("DELETE FROM scanned_area WHERE id=%s", (sid,))

    # Signature-based caches would miss a delete that leaves count+max unchanged
    # only in exotic cases; clear the current area explicitly after a hard delete.
    area_slug = areas.current_area().slug
    _coverage_cache.pop(area_slug, None)
    _missing_cache.pop(area_slug, None)

    return {
        "scan_id": sid,
        "removed_detections": len(det_ids),
        "removed_scanned_area": True,
    }


def merge_detections(
    con: psycopg.Connection, det_ids: list[int], *, actor: str = DEFAULT_ACTOR
) -> dict:
    """Combine several overlapping detections into one building outline.

    Why: The model sometimes splits one roof into multiple polygons; reviewers merge
    them into a single footprint instead of confirming duplicates.
    Inputs: Two or more detection ids, all with the same status (pending or confirmed).
    Returns: Metadata for the surviving row (merged geometry, area, ids rejected).
    Side effects: Updates the lowest id with the union geometry; other ids become
    ``rejected`` with ``superseded_by`` pointing at the survivor and their prior
    outlines and metadata preserved in ``detection_event``. Disjoint buildings
    cannot be merged; only negligible detached slivers may be discarded.
    """
    from shapely.ops import unary_union

    unique = sorted({int(i) for i in det_ids})
    if len(unique) < 2:
        raise ValueError("merge requires at least two detection ids")

    placeholders = db.placeholders(len(unique))

    with con.transaction():
        rows = con.execute(
            f"SELECT id, {db.GEOM_READ}, model, confidence, review_status,"
            " to_jsonb(d) - 'geom' AS snapshot, encode(ST_AsEWKB(geom), 'hex') AS geometry_ewkb_hex"
            " FROM detection d"
            f" WHERE id IN ({placeholders}) ORDER BY id FOR UPDATE",
            unique,
        ).fetchall()
        if len(rows) != len(unique):
            raise KeyError("unknown detection id")

        statuses = {r["review_status"] for r in rows}
        if len(statuses) != 1:
            raise ValueError("all detections must share the same status to merge")
        status = statuses.pop()
        if status not in ("pending", "confirmed"):
            raise ValueError("only pending or confirmed detections can be merged")

        geoms = [shape(json.loads(r["geometry"])) for r in rows]
        merged = unary_union(geoms)
        if merged.geom_type == "GeometryCollection":
            polys = [g for g in merged.geoms if g.geom_type in ("Polygon", "MultiPolygon")]
            if not polys:
                raise ValueError("merge produced no polygon")
            merged = unary_union(polys)
        # A MultiPolygon result means the inputs don't actually overlap enough to form
        # one shape (disjoint, or only touch at a point/edge). Silently keeping the
        # largest piece used to discard the other detection's real footprint with no
        # warning. Tolerate only negligible slivers (< 1% of total input area, e.g.
        # floating-point noise at a shared edge) — anything bigger is a genuine second
        # building and the merge must be rejected so the reviewer picks different ids.
        if merged.geom_type == "MultiPolygon":
            total_area = sum(g.area for g in geoms)
            pieces = sorted(merged.geoms, key=lambda g: g.area, reverse=True)
            discarded_area = sum(g.area for g in pieces[1:])
            if total_area <= 0 or discarded_area / total_area > 0.01:
                raise ValueError(
                    "selected detections do not overlap enough to merge into one"
                    " building — they produced separate, disjoint shapes"
                )
            merged = pieces[0]
        if merged.geom_type != "Polygon" or merged.is_empty:
            raise ValueError("merge did not produce a single polygon")

        geom_json = json.dumps(mapping(merged))
        area_m2, compact = metrics(merged)
        lng_c, lat_c = merged.centroid.x, merged.centroid.y
        max_conf = max((r["confidence"] or 0.0) for r in rows)

        primary_id = unique[0]
        rejected = [i for i in unique if i != primary_id]
        geometry_before = {int(r["id"]): r["geometry"] for r in rows}
        snapshots = {int(r["id"]): {**r["snapshot"], "geometry_ewkb_hex": r["geometry_ewkb_hex"]} for r in rows}

        con.execute(
            f"UPDATE detection SET geom={db.GEOM_WRITE}, lng=%s, lat=%s, area_m2=%s,"
            " compactness=%s, confidence=%s WHERE id=%s",
            (
                geom_json,
                lng_c,
                lat_c,
                round(area_m2, 1),
                round(compact, 3),
                max_conf,
                primary_id,
            ),
        )
        # The survivor's old outline is only recoverable from here.
        record_event(
            con,
            primary_id,
            "merge_target",
            from_status=status,
            to_status=status,
            reason="merged_with_" + ",".join(str(i) for i in rejected),
            actor=actor,
            payload={
                "absorbed_ids": rejected,
                "previous_geometry": json.loads(geometry_before[primary_id]),
                "previous_detection": snapshots[primary_id],
            },
        )
        if rejected:
            q = db.placeholders(len(rejected))
            # superseded_by is what distinguishes "folded into another building"
            # from "judged a false positive" when someone reviews rejects later.
            con.execute(
                f"UPDATE detection SET review_status='rejected', reviewed_at=now(),"
                f" filter_reason='merged_into_{primary_id}', superseded_by=%s"
                f" WHERE id IN ({q})",
                [primary_id, *rejected],
            )
            for loser in rejected:
                record_event(
                    con,
                    loser,
                    "merge_absorbed",
                    from_status=status,
                    to_status="rejected",
                    reason=f"merged_into_{primary_id}",
                    actor=actor,
                    payload={
                        "merged_into": primary_id,
                        "previous_geometry": json.loads(geometry_before[loser]),
                        "previous_detection": snapshots[loser],
                    },
                )
            # Preserve household identities and their original geometry. Redirecting
            # them creates duplicate households on one roof and hides frame drift.
            # A rebuild removes stale entries while retaining the survivor's ID.

    return {
        "merged_id": primary_id,
        "rejected_ids": rejected,
        "status": status,
        "area_m2": round(area_m2, 1),
        "compactness": round(compact, 3),
        "lng": round(lng_c, 7),
        "lat": round(lat_c, 7),
    }


def insert_manual_detection(
    con: psycopg.Connection,
    geometry: dict,
    *,
    model: str = "paint",
    confidence: float | None = None,
    status: str = "pending",
    actor: str = DEFAULT_ACTOR,
) -> dict:
    """Add a hand-drawn building the model missed or wrongly filtered out.

    Why: Human reviewers can paint correct outlines on the map ("rescue" workflow).
    Inputs: GeoJSON geometry dict; optional model label (default ``paint``), confidence,
    and initial status.
    Returns: A GeoJSON ``Feature`` ready for the map layer (via ``detection_feature``).
    Side effects: Inserts one ``detection`` row with ``scan_id`` NULL (not tied to a scan).
    """
    if status not in ("pending", "confirmed"):
        raise ValueError("status must be pending or confirmed")
    geom = _repair_polygon(shape(geometry))
    if geom is None:
        raise ValueError("geometry must be a non-empty Polygon")
    area_m2, compact = metrics(geom)
    lng_c, lat_c = geom.centroid.x, geom.centroid.y
    reviewed = "now()" if status == "confirmed" else "NULL"
    with con.transaction():
        cur = con.execute(
            f"INSERT INTO detection(geom, lng, lat, model, confidence, area_m2,"
            f" compactness, scan_id, review_status, filter_reason, reviewed_at)"
            f" VALUES ({db.GEOM_WRITE},%s,%s,%s,%s,%s,%s,%s,%s,%s,{reviewed})"
            " RETURNING id",
            (
                json.dumps(mapping(geom)),
                lng_c,
                lat_c,
                model,
                confidence,
                round(area_m2, 1),
                round(compact, 3),
                None,
                status,
                None,
            ),
        )
        det_id = cur.fetchone()["id"]
        record_event(
            con,
            det_id,
            "manual_insert",
            to_status=status,
            actor=actor,
            payload={"model": model, "confidence": confidence},
        )
    row = con.execute(
        f"SELECT id, {db.GEOM_READ}, lng, lat, model, confidence, area_m2, compactness,"
        " scan_id, review_status, filter_reason, superseded_by FROM detection WHERE id=%s",
        (det_id,),
    ).fetchone()
    return detection_feature(row)


# --- Queries ------------------------------------------------------------------

def detection_feature(r: dict) -> dict:
    """Turn one database row into a GeoJSON Feature for the frontend.

    Why: The map and API speak GeoJSON; this keeps the conversion in one place.
    Inputs: A row dict selected with the ``db.GEOM_READ`` alias (has a ``geometry``
    GeoJSON-text key, not the raw PostGIS ``geom`` column).
    Returns: ``{type: Feature, geometry, properties}`` with id, status, metrics, etc.
    Side effects: None.
    """
    return {
        "type": "Feature",
        "geometry": json.loads(r["geometry"]),
        "properties": {
            "id": r["id"],
            "status": r["review_status"],
            "filter_reason": r["filter_reason"],
            # Present on rejected merge losers: the row this footprint became part
            # of. Distinguishes "folded into another building" from "not a building".
            "superseded_by": r.get("superseded_by"),
            "revision": r.get("revision"),
            "model": r["model"],
            "detector": r["model"],
            "confidence": r["confidence"],
            "area_m2": r["area_m2"],
            "compactness": r["compactness"],
            "scan_id": r["scan_id"],
            "lng": r["lng"],
            "lat": r["lat"],
        },
    }


# Features already downloaded, keyed by database + search_path, then detection id.
# Each entry is (row_version, feature). Bounded by the detection table size.
_feature_cache: dict[str, dict[int, tuple[str, dict]]] = {}
_feature_cache_lock = threading.Lock()
_FEATURE_CACHE_MAX = 200_000

# xmin alone repeats when one transaction updates a row twice; ctid does not.
_ROW_VERSION = "xmin::text || ctid::text AS row_version"


def _feature_cache_scope(con: psycopg.Connection) -> str:
    params = con.info.get_parameters()
    return "|".join(
        str(params.get(k, "")) for k in ("host", "port", "dbname", "user", "options")
    )


def query_detections(
    con: psycopg.Connection,
    status: str | None,
    bbox: tuple[float, float, float, float] | None,
) -> list[dict]:
    """List detections for the review map, optionally filtered by status and bounds.

    Why: The UI loads buildings in the current viewport and/or by review tab
    (pending vs confirmed vs rejected). Every open browser re-requests this
    whenever anyone edits anything, and shipping every polygon from the database
    each time was most of the project's egress. The first query returns only
    ids and row versions; outlines are fetched for rows not already cached at
    that version.
    Inputs: Optional ``status`` filter; optional ``bbox`` (min_lng, min_lat, max_lng, max_lat).
    Returns: List of GeoJSON features, ordered by id.
    Side effects: Read-only database queries; fills the in-process feature cache.
    Bbox filtering uses ST_Intersects against the ``idx_detection_geom`` GIST index.
    """
    where, args = [], []
    if status:
        where.append("review_status=%s")
        args.append(status)
    if bbox:
        where.append("ST_Intersects(geom, ST_MakeEnvelope(%s,%s,%s,%s,4326))")
        args += [bbox[0], bbox[1], bbox[2], bbox[3]]
    sql = f"SELECT id, {_ROW_VERSION} FROM detection"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id"
    versions = [(r["id"], r["row_version"]) for r in con.execute(sql, args).fetchall()]

    scope = _feature_cache_scope(con)
    found: dict[int, dict] = {}
    stale: list[int] = []
    with _feature_cache_lock:
        cache = _feature_cache.setdefault(scope, {})
        for det_id, version in versions:
            entry = cache.get(det_id)
            if entry is not None and entry[0] == version:
                found[det_id] = entry[1]
            else:
                stale.append(det_id)

    if stale:
        rows = con.execute(
            f"SELECT id, {db.GEOM_READ}, lng, lat, model, confidence, area_m2, compactness,"
            " scan_id, review_status, filter_reason, superseded_by,"
            f" xmin::text AS revision, {_ROW_VERSION}"
            " FROM detection WHERE id = ANY(%s)",
            (stale,),
        ).fetchall()
        fresh = {r["id"]: (r["row_version"], detection_feature(r)) for r in rows}
        found.update((det_id, entry[1]) for det_id, entry in fresh.items())
        with _feature_cache_lock:
            if len(cache) + len(fresh) > _FEATURE_CACHE_MAX:
                cache.clear()
            cache.update(fresh)

    out = []
    for det_id, _version in versions:
        feature = found.get(det_id)
        if feature is None:
            continue  # deleted between the two queries
        if status and feature["properties"]["status"] != status:
            continue  # status changed between the two queries
        out.append(
            {"type": "Feature", "geometry": feature["geometry"], "properties": dict(feature["properties"])}
        )
    return out


def query_detection_summaries(con: psycopg.Connection, status: str) -> list[dict]:
    """List detection rows for the review queue without geometry.

    Why: The sidebar only needs id, centroid, and scores. ``ST_AsGeoJSON`` of
    every pending polygon is what makes the queue slow once a scan covers the
    city; the map asks for polygons separately, and only for the viewport
    once the count is large.
    """
    rows = con.execute(
        "SELECT id, lng, lat, model, confidence, area_m2, xmin::text AS revision"
        " FROM detection WHERE review_status=%s ORDER BY id",
        (status,),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "revision": r["revision"],
            "lng": r["lng"],
            "lat": r["lat"],
            "model": r["model"],
            "confidence": r["confidence"],
            "area_m2": r["area_m2"],
        }
        for r in rows
    ]


def count_detections(
    con: psycopg.Connection,
    status: str | None,
    bbox: tuple[float, float, float, float] | None,
) -> int:
    """Count detections matching the same filters as ``query_detections``.

    Why: Callers that only need "how many" (agent tools, progress readouts) used
    to call ``query_detections`` and take ``len()`` — that decodes every polygon
    to GeoJSON only to discard it.
    Inputs: Optional ``status``; optional ``bbox`` (min_lng, min_lat, max_lng, max_lat).
    Returns: Number of matching rows.
    Side effects: Read-only; bbox filtering uses the ``idx_detection_geom`` GIST index.
    """
    sql = "SELECT COUNT(*) n FROM detection"
    where, args = [], []
    if status:
        where.append("review_status=%s")
        args.append(status)
    if bbox:
        where.append("ST_Intersects(geom, ST_MakeEnvelope(%s,%s,%s,%s,4326))")
        args += [bbox[0], bbox[1], bbox[2], bbox[3]]
    if where:
        sql += " WHERE " + " AND ".join(where)
    return int(con.execute(sql, args).fetchone()["n"])


def top_pending(con: psycopg.Connection, limit: int) -> list[dict]:
    """Highest-confidence pending detections, without their geometry.

    Why: The review queue head ("what should I look at next?") only needs a few
    rows of metadata; sorting the whole pending set in Python meant loading every
    outline in the queue.
    Inputs: ``limit`` rows to return (at least 1).
    Returns: List of ``{id, confidence, area_m2, lat, lng}`` ordered by confidence
    descending, then id, so the order is stable across calls.
    Side effects: Read-only.
    """
    rows = con.execute(
        "SELECT id, confidence, area_m2, lat, lng FROM detection"
        " WHERE review_status='pending'"
        " ORDER BY COALESCE(confidence, 0) DESC, id"
        " LIMIT %s",
        (max(1, int(limit)),),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "confidence": r["confidence"],
            "area_m2": r["area_m2"],
            "lat": r["lat"],
            "lng": r["lng"],
        }
        for r in rows
    ]


# --- Coverage -----------------------------------------------------------------

def _island_boundary():
    """Outline of the current area used for coverage math (scanned vs remaining).

    Why: Progress is reported as percent of the area covered, not an abstract bbox.
    Returns: A shapely polygon/multipolygon in WGS84 — from the area's boundary
    GeoJSON if present, otherwise its configured rectangular bbox fallback (this
    is the normal state for an area with no reference data yet, e.g. Ann Arbor).
    Side effects: Reads reference file from disk when available.
    """
    area = areas.current_area()
    path = area.boundary_path
    if path.exists():
        gj = json.loads(path.read_text())
        feats = gj["features"] if gj.get("type") == "FeatureCollection" else [gj]
        from shapely.ops import unary_union

        return unary_union([shape(f["geometry"]) for f in feats])
    return box(*area.bbox)


# Coverage unions every scanned_area polygon — seconds of shapely work once an
# area has thousands of scans. It only changes when a new scan is recorded, so
# cache it against a cheap signature of the scanned_area table. Keyed by area
# slug: each area's Postgres schema already isolates its own rows, but the
# signature alone (count, max id) can't tell two areas apart if they happen to
# match, so the cache would silently serve one area's coverage % to another.
_coverage_cache: dict[str, tuple[tuple, dict]] = {}


def _scanned_area_signature(con: psycopg.Connection) -> tuple:
    """Cheap fingerprint of ``scanned_area`` — (row count, max id).

    Why: Lets ``coverage`` reuse its last result until a scan is added or undone,
    without hashing megabytes of geometry. Appends and deletes both change the
    count (and usually max id), so this is enough to notice any change.
    """
    row = con.execute("SELECT COUNT(*) n, COALESCE(MAX(id), 0) m FROM scanned_area").fetchone()
    return (int(row["n"]), int(row["m"]))


def coverage(con: psycopg.Connection) -> dict:
    """Compute how much of the current area has been scanned and what is left.

    Why: Planners and the dashboard need "how far along are we?" not just building counts.
    Returns: ``{scanned, remaining, pct_scanned}`` — shapely geometries in WGS84 plus
    percent of city area covered by the union of all ``scanned_area`` footprints.
    Side effects: Read-only; unions all scan polygons and subtracts from city boundary.
    Result is memoised per process against ``_scanned_area_signature``.
    """
    from shapely.ops import unary_union

    area_slug = areas.current_area().slug
    signature = _scanned_area_signature(con)
    cached = _coverage_cache.get(area_slug)
    if cached is not None and cached[0] == signature:
        return cached[1]

    rows = con.execute(f"SELECT {db.GEOM_READ} FROM scanned_area").fetchall()
    boundary = _island_boundary()
    if not rows:
        result = {"scanned": None, "remaining": boundary, "pct_scanned": 0.0}
        _coverage_cache[area_slug] = (signature, result)
        return result
    # Union all scan footprints (overlapping squares count once), then clip to city.
    scanned = unary_union([shape(json.loads(r["geometry"])) for r in rows])
    remaining = boundary.difference(scanned)
    b_m = _shp_transform(_to_metric, boundary)
    covered_m = _shp_transform(_to_metric, scanned.intersection(boundary))
    # Area ratio in meters² so percent is not distorted by lat/lng degrees.
    pct = 100.0 * covered_m.area / b_m.area if b_m.area > 0 else 0.0
    result = {"scanned": scanned, "remaining": remaining, "pct_scanned": round(pct, 2)}
    _coverage_cache[area_slug] = (signature, result)
    return result


# --- Stats ----------------------------------------------------------------------

# Lazy cache for Microsoft building footprints spatial index (see ``_ms_footprints_tree``),
# keyed by area slug — an unkeyed cache would let whichever area's request loads
# it first "win" that tree for every other area's requests for the rest of the
# process's life (Ann Arbor has no such file at all yet, so it must not be able
# to inherit ann_arbor's).
_ms_tree_cache: dict[str, tuple] = {}


def _ms_footprints_tree():
    """Load the current area's reference footprints for "new building" statistics.

    Why: Confirmed detections that do not appear in the reference dataset may be
    genuine new finds worth highlighting on the dashboard.
    Returns: ``(STRtree, list of metric geometries)`` or ``None`` if this area has
    no reference file yet (the normal state for an area with no data pipeline
    run, e.g. Ann Arbor before any Microsoft-footprints ingest).
    Side effects: Reads ``ms_footprints.geojson`` once per area and caches it;
    populates cache on first successful load so a later fetch works without restart.
    Matching rule (same as ``diff.py``): overlap ≥ ``COVER_THRESHOLD`` of detection area,
    or detection centroid inside a reference polygon → considered already known.
    """
    area = areas.current_area()
    cached = _ms_tree_cache.get(area.slug)
    if cached is not None:
        return cached
    for d in (area.reference_dir, area.frontend_data_dir):
        path = d / "ms_footprints.geojson"
        if path.exists():
            gj = json.loads(path.read_text())
            geoms = [
                _shp_transform(_to_metric, shape(f["geometry"])) for f in gj["features"]
            ]
            result = (STRtree(geoms), geoms)
            _ms_tree_cache[area.slug] = result
            return result
    return None


# `candidate_missing` walks every confirmed geometry through an STRtree — far too
# expensive to redo on every stats poll. Memoise against the confirmed set's
# shape, per area for the same reason `_coverage_cache` is keyed above.
_missing_cache: dict[str, tuple[tuple, int]] = {}


def _confirmed_signature(con: psycopg.Connection) -> tuple:
    """Cheap fingerprint of the confirmed set — (count, max id, id sum).

    The id sum is what makes this safe: confirming one detection while rejecting
    another leaves both the count and the max id unchanged, and the cached
    "missing from Microsoft" number would silently go stale.
    """
    row = con.execute(
        "SELECT COUNT(*) n, COALESCE(MAX(id), 0) m, COALESCE(SUM(id), 0) s"
        " FROM detection WHERE review_status='confirmed'"
    ).fetchone()
    return (int(row["n"]), int(row["m"]), int(row["s"]))


def _missing_from_ms(con: psycopg.Connection) -> int | None:
    """Count confirmed detections that look absent from Microsoft's footprint layer.

    Why: Powers the ``candidate_missing`` stat—buildings humans confirmed that may not
    exist in the public baseline dataset.
    Returns: Integer count, or ``None`` if Microsoft footprints have not been downloaded.
    Side effects: Read-only query on ``detection``; uses cached spatial index when
    available and memoises the count per confirmed-set signature.
    """
    area_slug = areas.current_area().slug
    if con.execute("SELECT EXISTS (SELECT 1 FROM baseline_footprint) AS loaded").fetchone()["loaded"]:
        return con.execute(
            """SELECT count(*) AS count FROM detection d
               WHERE d.review_status='confirmed' AND NOT EXISTS (
                 SELECT 1 FROM baseline_footprint b WHERE ST_Intersects(b.geom,d.geom)
                   AND (ST_Covers(b.geom,ST_Centroid(d.geom))
                    OR ST_Area(ST_Transform(ST_Intersection(d.geom,b.geom),%s))
                       >= %s * ST_Area(ST_Transform(d.geom,%s))))""",
            (config.METRIC_SRID, config.COVER_THRESHOLD, config.METRIC_SRID),
        ).fetchone()["count"]
    if not config.DATABASE_SCHEMA:
        return None
    found = _ms_footprints_tree()
    if found is None:
        return None
    signature = _confirmed_signature(con)
    cached = _missing_cache.get(area_slug)
    if cached is not None and cached[0] == signature:
        return cached[1]
    tree, geoms = found
    missing = 0
    for feature in query_detections(con, "confirmed", None):
        g = _shp_transform(_to_metric, shape(feature["geometry"]))
        known = False
        for j in tree.query(g, predicate="intersects"):
            ref = geoms[int(j)]
            # "Known" if Microsoft polygon covers most of our footprint or contains its center.
            if g.area > 0 and g.intersection(ref).area / g.area >= config.COVER_THRESHOLD:
                known = True
                break
            if ref.contains(g.centroid):
                known = True
                break
        missing += 0 if known else 1
    _missing_cache[area_slug] = (signature, missing)
    return missing


def stats(con: psycopg.Connection, *, light: bool = False) -> dict:
    """Aggregate dashboard numbers for the review workflow.

    Why: One call gives the UI totals by status, scan count, city coverage %, and
    how many confirmed buildings might be missing from Microsoft data.

    Inputs: ``light=True`` returns only the cheap status counts and skips both
    coverage and the Microsoft comparison. The frontend polls stats every few
    seconds while a batch scan runs; those two fields are the expensive ones and
    are not needed for a count badge.

    Returns: Dict with keys ``pending``, ``confirmed``, ``rejected``, ``total``,
    ``candidate_missing``, ``pct_scanned``, ``scans``. In light mode
    ``candidate_missing`` and ``pct_scanned`` are ``None``.
    Side effects: Read-only queries; delegates to ``coverage`` and ``_missing_from_ms``.
    """
    by_status = {s: 0 for s in REVIEW_STATUSES}
    for r in con.execute(
        "SELECT review_status s, COUNT(*) n FROM detection GROUP BY review_status"
    ).fetchall():
        if r["s"] in by_status:
            by_status[r["s"]] = r["n"]
    scans = con.execute("SELECT COUNT(*) n FROM scanned_area").fetchone()["n"]
    if light:
        return {
            **by_status,
            "total": sum(by_status.values()),
            "candidate_missing": None,
            "pct_scanned": None,
            "scans": scans,
            "light": True,
        }
    cov = coverage(con)
    return {
        **by_status,
        "total": sum(by_status.values()),
        "candidate_missing": _missing_from_ms(con),
        "pct_scanned": cov["pct_scanned"],
        "scans": scans,
        # Stated rather than omitted so a client can tell "coverage is current"
        # apart from "this response never carried coverage".
        "light": False,
    }
