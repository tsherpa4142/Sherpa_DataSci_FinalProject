"""Paginated detection table queries for the API (Python).

Builds filtered/sorted SQL for ``GET /api/detections/table``; geometry is read
via ``db.GEOM_READ`` but list endpoints can omit heavy polygons.
"""
from fastapi import HTTPException
SORTS = {"id": "d.id", "status": "d.review_status", "model": "d.model", "area_m2": "d.area_m2", "confidence": "d.confidence", "reviewed_at": "d.reviewed_at"}

def page(con, *, limit=100, offset=0, status=None, bbox=None, ids=None, exact_id=None, sort="id", direction="asc"):
    """Return a bounded page of footprint attributes with a count from the same snapshot."""
    where, args = [], []
    if status: where.append("d.review_status=%s"); args.append(status)
    if bbox:
        where.append("ST_Intersects(d.geom, ST_MakeEnvelope(%s,%s,%s,%s,4326))"); args.extend(bbox)
    if ids is not None: where.append("d.id=ANY(%s)"); args.append(ids)
    if exact_id is not None: where.append("d.id=%s"); args.append(exact_id)
    clause = " WHERE " + " AND ".join(where) if where else ""
    # Same snapshot for the count and the bounded rows. No ST_AsGeoJSON here.
    with con.transaction():
        con.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        total = con.execute("SELECT count(*) n FROM detection d" + clause, args).fetchone()["n"]
        rows = con.execute(
            "SELECT d.id, d.review_status AS status, d.model, d.area_m2, d.confidence, d.lng, d.lat,"
            " d.reviewed_at, d.xmin::text AS revision, e.actor AS reviewer"
            " FROM detection d LEFT JOIN LATERAL (SELECT actor FROM detection_event WHERE detection_id=d.id"
            " ORDER BY id DESC LIMIT 1) e ON true" + clause +
            f" ORDER BY {SORTS[sort]} {direction} NULLS LAST, d.id {direction} LIMIT %s OFFSET %s",
            [*args, limit, offset],
        ).fetchall()
    return {"rows": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}

def guard(con, ids, expected):
    """Call in the SAME transaction as the write. Row locks survive nested transactions."""
    if expected is None: return  # compatibility for existing scripts and web clients
    unique = sorted(set(ids))
    if set(expected) != {str(i) for i in unique}:
        raise HTTPException(409, "Selection has no complete revision snapshot. Refresh and select again.")
    rows = con.execute("SELECT id, xmin::text AS revision FROM detection WHERE id=ANY(%s) ORDER BY id FOR UPDATE", (unique,)).fetchall()
    if len(rows) != len(unique) or any(expected[str(r["id"])] != r["revision"] for r in rows):
        raise HTTPException(409, "Another reviewer changed this selection. Refresh and inspect it before trying again.")
