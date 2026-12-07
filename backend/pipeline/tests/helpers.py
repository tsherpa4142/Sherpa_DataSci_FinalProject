"""Shared helpers for accuracy tests (imported by test modules)."""
from __future__ import annotations

import json

from shapely.geometry import box, mapping


def square_poly(lng: float, lat: float, half_deg: float = 0.00015) -> dict:
    return mapping(box(lng - half_deg, lat - half_deg, lng + half_deg, lat + half_deg))


def insert_detection(con, *, geom, status="pending", confidence=0.5, model="test"):
    import db
    import scan_store
    from shapely.geometry import shape

    g = shape(geom)
    area, compact = scan_store.metrics(g)
    cur = con.execute(
        f"INSERT INTO detection(geom, lng, lat, model, confidence, area_m2, compactness, review_status)"
        f" VALUES ({db.GEOM_WRITE},%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (
            json.dumps(geom),
            g.centroid.x,
            g.centroid.y,
            model,
            confidence,
            area,
            compact,
            status,
        ),
    )
    det_id = cur.fetchone()["id"]
    con.commit()
    return int(det_id)
