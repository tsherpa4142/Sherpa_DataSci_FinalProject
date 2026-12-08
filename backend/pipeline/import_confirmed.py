"""Validate and load a confirmed-footprint GeoJSON export into PostGIS.

The import uses det_id as the database-wide detection key. The API accepts
merge and overwrite modes with the same fields as the map's GeoJSON export."""
from __future__ import annotations

import json
import math
from typing import Any, Literal

from psycopg import sql
from shapely.geometry import shape

import db

ImportMode = Literal["merge", "overwrite"]

REQUIRED_COLLECTION = ("type", "features")


def _polygonal_part(collection: dict) -> dict | None:
    """Reduce a GeometryCollection to just its Polygon/MultiPolygon members.

    Why: PostGIS ``ST_MakeValid`` can turn one repaired footprint into a
    GeometryCollection of polygons plus dangling lines. Only the areal parts are
    a building; the lines carry no area and are dropped.

    Returns: a Polygon (single part), a MultiPolygon (several), or None when the
    collection holds no polygonal member at all, which the caller reports as a
    malformed feature.
    """
    rings: list = []
    for part in collection.get("geometries") or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "Polygon":
            rings.append(part.get("coordinates"))
        elif part.get("type") == "MultiPolygon":
            rings.extend(part.get("coordinates") or [])
    if not rings:
        return None
    if len(rings) == 1:
        return {"type": "Polygon", "coordinates": rings[0]}
    return {"type": "MultiPolygon", "coordinates": rings}


def parse_confirmed_export(payload: Any) -> list[dict]:
    """Validate export-shaped GeoJSON and return normalized detection dicts.

    Raises:
        ValueError: malformed structure or missing required geometry fields.
    """
    if not isinstance(payload, dict):
        raise ValueError("JSON root must be an object (GeoJSON FeatureCollection)")
    if payload.get("type") != "FeatureCollection":
        raise ValueError('JSON must be a GeoJSON FeatureCollection (type="FeatureCollection")')
    features = payload.get("features")
    if not isinstance(features, list):
        raise ValueError("FeatureCollection.features must be an array")
    if len(features) == 0:
        raise ValueError("FeatureCollection has no features to import")

    out: list[dict] = []
    for i, f in enumerate(features):
        if not isinstance(f, dict):
            raise ValueError(f"features[{i}] must be an object")
        if f.get("type") != "Feature":
            raise ValueError(f"features[{i}].type must be \"Feature\"")
        geom = f.get("geometry")
        if isinstance(geom, dict) and geom.get("type") == "GeometryCollection":
            # ST_MakeValid (db.GEOM_WRITE) repairs a self-intersecting footprint
            # into a MultiPolygon plus leftover LineString slivers, wrapped in a
            # GeometryCollection. Those rows export as-is, so an export taken from
            # a live database could not be imported back — keep the polygonal
            # parts and drop the zero-area slivers.
            geom = _polygonal_part(geom)
        if not isinstance(geom, dict) or geom.get("type") not in ("Polygon", "MultiPolygon"):
            raise ValueError(
                f"features[{i}] needs a Polygon or MultiPolygon geometry"
            )
        try:
            g = shape(geom)
            if g.is_empty:
                raise ValueError("empty geometry")
            west, south, east, north = g.bounds
            if not (all(math.isfinite(v) for v in g.bounds)
                    and -180 <= west <= east <= 180 and -90 <= south <= north <= 90):
                raise ValueError("coordinates must be finite WGS84 longitude/latitude")
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"features[{i}] has invalid geometry: {e}") from e

        props = f.get("properties")
        if props is None:
            props = {}
        if not isinstance(props, dict):
            raise ValueError(f"features[{i}].properties must be an object")

        det_id = props.get("det_id", props.get("id"))
        if det_id is not None:
            if isinstance(det_id, bool) or (isinstance(det_id, float) and not det_id.is_integer()):
                raise ValueError(f"features[{i}].properties.det_id must be an integer")
            try:
                det_id = int(det_id)
            except (TypeError, ValueError) as e:
                raise ValueError(f"features[{i}].properties.det_id must be an integer") from e
            if not 0 < det_id <= 9223372036854775807:
                raise ValueError(f"features[{i}].properties.det_id must be positive")

        lng = props.get("lng")
        lat = props.get("lat")
        if lng is None or lat is None:
            c = g.centroid
            lng, lat = c.x, c.y
        try:
            lng_f = float(lng)
            lat_f = float(lat)
        except (TypeError, ValueError) as e:
            raise ValueError(f"features[{i}] lng/lat must be numbers") from e
        if not (-180 <= lng_f <= 180 and -90 <= lat_f <= 90):
            raise ValueError(f"features[{i}] lng/lat must be finite WGS84 coordinates")

        scan_id = props.get("scan_id")
        if scan_id is not None:
            try:
                scan_id = int(scan_id)
            except (TypeError, ValueError) as e:
                raise ValueError(f"features[{i}].properties.scan_id must be an integer") from e

        def _opt_float(key: str) -> float | None:
            v = props.get(key)
            if v is None:
                return None
            try:
                number = float(v)
                if not math.isfinite(number):
                    raise ValueError("must be finite")
                return number
            except (TypeError, ValueError) as e:
                raise ValueError(f"features[{i}].properties.{key} must be a number") from e

        model = props.get("model") or props.get("detector") or "imported"
        review_status = props.get("review_status") or props.get("status") or "confirmed"
        if review_status not in ("pending", "confirmed", "rejected"):
            raise ValueError(
                f"features[{i}].properties.review_status must be pending, confirmed, or rejected"
            )
        out.append(
            {
                "det_id": det_id,
                "geometry": json.dumps(geom),
                "lng": lng_f,
                "lat": lat_f,
                "model": str(model),
                "confidence": _opt_float("confidence"),
                "area_m2": _opt_float("area_m2"),
                "compactness": _opt_float("compactness"),
                "scan_id": scan_id,
                "review_status": review_status,
            }
        )
    return out


def import_confirmed_detections(
    con, rows: list[dict], mode: ImportMode, *, actor: str = "human", expected_revisions: dict[str,str] | None = None
) -> dict:
    """Import atomically, retaining every replaced row's previous state in history.

    Overwrite mode initializes an empty table. Merge matches existing rows by
    detection ID and records their previous state. A full database backup is
    required to restore the review history and other research tables.
    """
    from scan_store import record_event

    if mode not in ("merge", "overwrite"):
        raise ValueError('mode must be "merge" or "overwrite"')
    explicit = [r["det_id"] for r in rows if r["det_id"] is not None]
    if len(explicit) != len(set(explicit)):
        raise ValueError("Duplicate det_id values in import")
    inserted = updated = 0
    with con.transaction():
        # Serialize imports against other writers. Preflight checks, ID allocation,
        # geometry updates and their audit entries must succeed or fail together.
        con.execute("LOCK TABLE detection IN SHARE ROW EXCLUSIVE MODE")
        if mode == "overwrite" and con.execute("SELECT 1 FROM detection LIMIT 1").fetchone():
            raise ValueError(
                "Overwrite is disabled for a non-empty database to preserve review history. "
                "Use merge, or restore a full database backup into a separate database."
            )
        if expected_revisions is not None:
            import attribute_table
            existing_ids = [r["id"] for r in con.execute("SELECT id FROM detection WHERE id=ANY(%s)",(explicit,)).fetchall()]
            attribute_table.guard(con, existing_ids, expected_revisions)
        existing_scans = {int(r["id"]) for r in con.execute("SELECT id FROM scanned_area").fetchall()}
        # Reserve generated IDs before processing either kind of row. An
        # explicit ID near the end of the file can otherwise collide with an
        # earlier generated ID.
        sequence = con.execute(
            "SELECT ns.nspname, seq.relname FROM pg_class seq"
            " JOIN pg_namespace ns ON ns.oid = seq.relnamespace"
            " WHERE seq.oid = pg_get_serial_sequence('detection', 'id')::regclass"
        ).fetchone()
        if sequence:
            # Read the sequence relation itself. The catalog view does not
            # expose is_called, which distinguishes a reserved value from one
            # that nextval will still return.
            state = con.execute(
                sql.SQL("SELECT last_value, is_called FROM {}").format(
                    sql.Identifier(sequence["nspname"], sequence["relname"])
                )
            ).fetchone()
            reserved_through = state["last_value"] if state["is_called"] else state["last_value"] - 1
            largest_id = con.execute(
                "SELECT COALESCE(MAX(id), 0) AS id FROM detection"
            ).fetchone()["id"]
            required_through = max(largest_id, max(explicit, default=0))
            if required_through > reserved_through:
                con.execute(
                    "SELECT setval(pg_get_serial_sequence('detection', 'id')::regclass, %s, true)",
                    (required_through,),
                )
        for row in rows:
            det_id = row["det_id"]
            before = None
            if det_id is not None:
                before = con.execute(
                    "SELECT review_status, superseded_by, "
                    "(to_jsonb(d) - 'geom') || jsonb_build_object('geometry', ST_AsGeoJSON(geom)::jsonb,"
                    " 'geometry_ewkb_hex', encode(ST_AsEWKB(geom), 'hex'))"
                    " AS snapshot FROM detection d WHERE id=%s FOR UPDATE",
                    (det_id,),
                ).fetchone()
            if before and before["superseded_by"] is not None:
                raise ValueError(
                    f"Detection {det_id} was merged into {before['superseded_by']}; "
                    "import the surviving building instead."
                )
            review_status = row.get("review_status", "confirmed")
            values = (
                row["geometry"], row["lng"], row["lat"], row["model"],
                row["confidence"], row["area_m2"], row["compactness"],
                row["scan_id"] if row["scan_id"] in existing_scans else None,
            )
            reviewed = (
                "now()"
                if review_status in ("confirmed", "rejected")
                else "NULL"
            )
            if before:
                con.execute(
                    f"UPDATE detection SET geom={db.GEOM_WRITE}, lng=%s, lat=%s, model=%s,"
                    " confidence=%s, area_m2=%s, compactness=%s, scan_id=%s,"
                    f" review_status=%s, filter_reason=NULL, reviewed_at={reviewed} WHERE id=%s",
                    (*values, review_status, det_id),
                )
                updated += 1
            else:
                id_col = "id, " if det_id is not None else ""
                id_param = "%s," if det_id is not None else ""
                parameters = (det_id, *values) if det_id is not None else values
                det_id = con.execute(
                    f"INSERT INTO detection({id_col}geom, lng, lat, model, confidence,"
                    " area_m2, compactness, scan_id, review_status, reviewed_at)"
                    f" VALUES ({id_param}{db.GEOM_WRITE},%s,%s,%s,%s,%s,%s,%s,%s,{reviewed})"
                    " RETURNING id",
                    (*parameters, review_status),
                ).fetchone()["id"]
                inserted += 1
            record_event(
                con, det_id, "import_update" if before else "import_insert",
                from_status=before["review_status"] if before else None,
                to_status=review_status, actor=actor,
                payload={"previous_detection": before["snapshot"]} if before else None,
            )
        total = con.execute(
            "SELECT COUNT(*) n FROM detection WHERE review_status='confirmed'"
        ).fetchone()["n"]
    con.commit()
    return {
        "mode": mode, "imported": len(rows), "inserted": inserted,
        "updated": updated, "total_confirmed": total,
    }
