"""Serve Ann Arbor map layers, scans, review actions and exports through FastAPI.

The /docs route lists the endpoints. Segmentation runs in a separate model
worker, while this service manages requests and the PostGIS records."""
from __future__ import annotations

import csv
import io
import json
import math
import os
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import requests
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field
from shapely.geometry import mapping, shape

import api_security
import attribute_table
import areas
import config
import city_geometry
import city_scan
from imagery import fetch_scan_image
import db
import export_confirmed as confirmed_export
import job_queue
import models
import review_activity
import scan_store

# Route access tiers — see SECURITY.md for the full matrix.
SENSITIVE_READ = [Depends(api_security.require_api_key_if_configured)]
PROTECTED = [
    Depends(api_security.require_api_key_strict),
    Depends(api_security.rate_limit_mutation),
    Depends(api_security.limit_request_body),
    Depends(db.require_writable_database),
]


def _actor_from_header(x_reviewer: str = Header(default="", alias="X-Reviewer")) -> str:
    """Optional person label for detection_event.actor (shared audit trail)."""
    cleaned = (x_reviewer or "").strip()[:120]
    return cleaned or scan_store.DEFAULT_ACTOR


def _frame_stats_payload(con) -> dict:
    """Household frame summary + drift + last rebuild."""
    by_stratum = {
        r["stratum_id"]: r["n"]
        for r in con.execute(
            "SELECT stratum_id, COUNT(*) n FROM household GROUP BY stratum_id"
        ).fetchall()
    }
    total = con.execute("SELECT COUNT(*) n FROM household").fetchone()["n"]
    drift = {
        r["drift"]: r["n"]
        for r in con.execute("SELECT drift, COUNT(*) n FROM v_frame_drift GROUP BY 1").fetchall()
    }
    last_build = con.execute(
        "SELECT built_at, total_rows, added_rows, removed_rows, by_source, note"
        " FROM frame_build ORDER BY id DESC LIMIT 1"
    ).fetchone()
    last: dict | None = None
    if last_build:
        last = dict(last_build)
        if last.get("built_at") is not None:
            last["built_at"] = last["built_at"].isoformat()
        if last.get("by_source") is None:
            last["by_source"] = {}
    return {
        "by_stratum": by_stratum,
        "total": total,
        "drift": {
            "missing_from_frame": drift.get("missing_from_frame", 0),
            "stale_in_frame": drift.get("stale_in_frame", 0),
        },
        "last_build": last,
    }


# Fetch imagery and run a segmentation model; also mutation-rate limited.
EXPENSIVE = [
    *PROTECTED,
    Depends(api_security.rate_limit_scan),
]


class _SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach browser security headers to every API response."""
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        return response

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Check the database before serving requests; schema updates are maintainer work."""
    try:
        scan_store.connect().close()
    except Exception as exc:  # noqa: BLE001 - a broken DB must not block startup
        print(f"[review_api] schema warm-up skipped: {exc}")
    url_warn = db.database_url_startup_warning()
    if url_warn:
        print(url_warn)
    target = db.database_target()
    print(f"[review_api] database: {target['label']}")
    blocked = db.local_write_block_reason()
    if blocked:
        print(f"[review_api] WARNING: {blocked}")
    warning = api_security.startup_warning()
    if warning:
        print(warning)
    yield


# FastAPI application object — uvicorn imports this as `review_api:app`.
# Title appears in auto-generated API docs; routes are registered via decorators below.
# Interactive docs enumerate every destructive endpoint, so they can be turned
# off with DISABLE_OPENAPI=1 when this runs anywhere but a developer's machine.
app = FastAPI(
    title="Ann Arbor Footprints Review API",
    lifespan=_lifespan,
    docs_url=None if api_security.DISABLE_OPENAPI else "/docs",
    redoc_url=None if api_security.DISABLE_OPENAPI else "/redoc",
    openapi_url=None if api_security.DISABLE_OPENAPI else "/openapi.json",
    # Resolves X-CV-Area (default "ann_arbor") before any route runs and makes it
    # "current" for the request — see areas.py. Applying it here, once, means
    # none of the ~40 route decorators below need their own Depends(...) for
    # this; scan_store.connect()/db.connect() and the handful of review_api
    # helpers that read geography (grid cells, paint-click CRS, status file
    # paths) all just call areas.current_area() when they need it.
    dependencies=[Depends(areas.resolve_area)],
)

# Allow the Vite dev frontend to call this API from the browser when not proxied.
app.add_middleware(_SecurityHeadersMiddleware)
app.add_middleware(api_security.RequestSafetyMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=api_security.CORS_ORIGINS,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", api_security.API_KEY_HEADER, "X-CV-Area", "X-Reviewer", "Authorization", "If-Match"],
)

# When bound beyond localhost, reject unexpected Host headers (env ALLOWED_HOSTS).
_host = api_security.REVIEW_API_HOST.lower()
if _host not in ("127.0.0.1", "localhost", "::1"):
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=api_security.ALLOWED_HOSTS)


@app.exception_handler(Exception)
async def _internal_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Log full errors server-side; never return stack traces to clients."""
    if isinstance(exc, HTTPException):
        detail = exc.detail
        if isinstance(detail, str):
            detail = db.friendly_db_error(RuntimeError(detail)) if _looks_like_db_error(detail) else detail
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": detail},
            headers=getattr(exc, "headers", None),
        )
    print(f"[review_api] unhandled error on {request.method} {request.url.path}: {exc!r}")
    # Prefer a short DB message over a generic 500 when connect failed mid-request.
    if _looks_like_db_error(str(exc)):
        return JSONResponse(status_code=503, content={"detail": db.friendly_db_error(exc)})
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


def _looks_like_db_error(text: str) -> bool:
    """Recognize connection failures so callers receive a short useful database message."""
    low = (text or "").lower()
    return any(
        needle in low
        for needle in (
            "password authentication failed",
            "multiple connection attempts failed",
            "could not connect to server",
            "connection refused",
            "database password",
            "database connection",
            "could not connect to the database",
        )
    )


# Legal review outcomes for the older batch-pipeline `candidate` + `review` tables.
# The live scan loop uses scan_store.REVIEW_STATUSES instead; both paths coexist.
VALID_STATUS = {"pending", "confirmed", "rejected", "edited"}


def _con() -> db.psycopg.Connection:
    """Open a connection for the batch-pipeline `candidate` + `review` tables.

    Why: Several endpoints (/api/candidates, /api/review, households) query the
    `candidate` and `review` tables created by diff.py. They share the same
    PostGIS database as the live-scan tables now — this used to be a second
    SQLite file, kept separate because the two pipelines were built years
    apart; scan_store.connect() and _con() both just call db.connect() today.

    When used: Any handler that needs the legacy candidate/review schema.

    Returns: psycopg.Connection with dict-like row access.

    Side effects: Opens a network connection; caller must close().
    """
    return db.connect()


class ReviewIn(BaseModel):
    """Request body for POST /api/review — a human decision on one batch candidate.

    Why: The batch pipeline (diff.py) produces candidate footprints that reviewers
    accept, reject, or edit before they enter the study frame.

    When used: Frontend posts after a reviewer clicks confirm/reject/edit on a
    candidate from the older pipeline (not live-scan detections).

    Fields:
        candidate_id — primary key in the `candidate` table
        status — pending | confirmed | rejected | edited
        edited_geometry — optional GeoJSON polygon if the reviewer redrew the outline
        reviewer — optional name/label for audit trail
        note — optional free-text comment
    """

    candidate_id: str
    status: str
    edited_geometry: dict | None = None
    reviewer: str | None = None
    note: str | None = None


class ScanIn(BaseModel):
    """Request body for POST /api/scan — parameters for a live CV footprint scan.

    Why: Reviewers draw a circle on the map and pick a model; this struct carries
    everything needed to fetch imagery, run the model, and filter/store results.

    When used: Every live scan from the map UI.

    Key fields:
        bbox — [west, south, east, north] in WGS84 degrees (imagery extent)
        model / engine — footprint model name (sam3, yolo, yolo_world); `model` wins
        center, radius_m — optional circle filter; detections outside are dropped
        auto_confirm — if True, survivors skip the pending queue and land as confirmed
        width, height — legacy image size hints (bbox aspect drives actual size)
    """

    bbox: list[float]  # [west, south, east, north] in WGS84
    # Footprint model: sam3 | yolo | yolo_world.
    # `engine` is the legacy name for the same thing — kept so the existing frontend
    # keeps working. `model` wins if both are sent; sam3 if neither is.
    model: str | None = None
    engine: str | None = None
    width: int = 1024
    height: int = 1024
    center: list[float] | None = None  # [lat, lng] of the scan circle
    radius_m: float | None = None  # circle radius (m); detections outside are dropped
    # Multi-circle scans skip the review queue: survivors land as confirmed.
    auto_confirm: bool = False
    # City batch scans: re-check confirmed buildings in the bbox with image filters
    # and auto-reject clear vegetation / open-field / size junk (not "SAM missed it").
    revalidate_confirmed: bool = False
    # Normally a roof a reviewer explicitly rejected stays rejected on re-scan, so
    # the same false positive does not keep reappearing in the queue. Set this when
    # you genuinely want to reconsider those (e.g. after switching model).
    allow_redetect: bool = False

    def model_name(self) -> str:
        """Resolve which footprint model to run from possibly redundant request fields.

        Why: The frontend historically sent `engine`; newer code sends `model`.
        This picks one name so downstream code does not duplicate that logic.

        Returns: Lowercase model id, defaulting to "sam3".
        """
        return (self.model or self.engine or "sam3").strip().lower()


# --- Liveness / model catalog (dev scripts + scan UI dropdown) --------------

@app.get("/api/health", response_model=None)
def health():
    """Liveness + database readiness for the review UI.

    Why: The frontend treats a failed health check as "Review API unreachable".
    Process-up but DATABASE_URL wrong still breaks every scan/erase; probing the
    DB here surfaces that as a clear banner instead of a multi-line auth dump in
    the Scan panel after the user clicks Scan square.

    Returns: ``{"status":"ok","database":"ok","database_target":{...}}`` when
    Postgres accepts a connect, or HTTP 503 with a short ``detail`` when it does
    not. ``database_target`` (see db.database_target) tells the UI whether it is
    on the shared database or a local copy whose edits are blocked.
    """
    try:
        db.connect().close()
    except Exception as exc:  # noqa: BLE001 — health must never raise unexpectedly
        detail = db.friendly_db_error(exc)
        print(f"[review_api] health database check failed: {exc!r}")
        raise HTTPException(503, detail) from exc
    return {"status": "ok", "database": "ok", "database_target": db.database_target()}


@app.get("/api/sync-state")
def sync_state() -> dict:
    """Cheap change tokens so each open browser notices the other reviewer's edits.

    Why: every client loads detections and grid progress once, then only patches
    its own changes. Without this, a colleague's confirms and finished cells
    stay invisible until a manual reload. The frontend polls this every few
    seconds and reloads only the part whose token moved.

    Returns: ``{"detections": str, "grid": str}`` — opaque; compare for equality.
    """
    con = scan_store.connect()
    try:
        det = con.execute(
            "SELECT COUNT(*) AS n,"
            " COUNT(*) FILTER (WHERE review_status = 'confirmed') AS confirmed,"
            " COALESCE(MAX(id), 0) AS max_id, MAX(reviewed_at) AS reviewed,"
            " (SELECT COALESCE(MAX(id), 0) FROM detection_event) AS max_event"
            " FROM detection"
        ).fetchone()
        grid = con.execute(
            "SELECT"
            " (SELECT COUNT(*) FROM grid_review_section) AS n,"
            " (SELECT MAX(updated_at) FROM grid_review_section) AS updated,"
            " (SELECT COUNT(*) FROM grid_community_review) AS community_n,"
            " (SELECT MAX(updated_at) FROM grid_community_review) AS community_updated"
        ).fetchone()
    finally:
        con.close()
    return {
        "detections": f"{det['n']}:{det['confirmed']}:{det['max_id']}:{det['max_event']}:{det['reviewed']}",
        "grid": (
            f"{grid['n']}:{grid['updated']}:{grid['community_n']}:{grid['community_updated']}"
        ),
    }


@app.get("/api/models")
def list_models() -> dict:
    """List footprint models the reviewer can select in the scan UI.

    Why: The map dropdown must stay in sync with models/ registry without hardcoding.

    Returns: Available model names, default (sam3), and entrance_model (SAM 3 only).

    Depends on: models.available_models(), models.ENTRANCE_MODEL.
    """
    return {
        "models": models.available_models(),
        "default": "sam3",
        "entrance_model": models.ENTRANCE_MODEL,  # entrances are SAM 3 only
    }


def _tag_image_filters(features: list[dict], img: bytes, bbox, center, radius_m) -> None:
    """Tag non-building surfaces and out-of-circle detections (never drawn as pending).

    Why: CV models often segment trees, fields, or roofs outside the scan circle.
    Tagging here lets scan_store skip them at persist time so reviewers only see
    plausible buildings — and every model gets the same post-processing for fair A/B tests.

    When used: Immediately after _run_model returns, before persist_scan.

    Inputs:
        features — GeoJSON-like dicts (mutated in place: properties.filter_reason set)
        img — satellite JPEG aligned to bbox
        bbox — (west, south, east, north)
        center, radius_m — optional [lat, lng] + meters for circle clipping

    Side effects: Sets properties["filter_reason"] on filtered features; does not
    remove items from the list (persist layer reads the tag).

    Tagged reasons:
        outside_circle — footprint centroid/vertices outside the scan circle
        vegetation — green-dominant, low-texture canopy or lawn
        open_field — uniform earth/dirt paddocks SAM often mistakes for buildings

    Model-agnostic on purpose: every model's output goes through exactly these
    filters, so an A/B comparison comes down to the models and not to their
    post-processing.

    Surface rules (buildings-only):
      * vegetation — green-dominant pixels (trees/grass)
      * open_field — uniform earth/dry-grass/dirt texture (paddocks, bare lots)
        that SAM often segments as a giant "building"
    Roofs are typically higher-texture (edges, shadows) and gray/white/red/metal,
    so they survive both checks.
    """
    import numpy as np  # noqa: PLC0415
    from PIL import Image, ImageDraw  # noqa: PLC0415

    west, south, east, north = bbox
    if east <= west or north <= south:
        return
    arr = np.asarray(Image.open(io.BytesIO(img)).convert("RGB"))
    H, W = arr.shape[:2]

    def _patch_for(ring):
        """Pixels INSIDE the polygon (not its bbox — bbox drags in surrounding
        lawn/trees and made the vegetation filter eat whole neighborhoods)."""
        xs = [(p[0] - west) / (east - west) * W for p in ring]
        ys = [(north - p[1]) / (north - south) * H for p in ring]
        c0, c1 = max(0, int(min(xs))), min(W, int(max(xs)) + 1)
        r0, r1 = max(0, int(min(ys))), min(H, int(max(ys)) + 1)
        if c1 <= c0 or r1 <= r0:
            return None
        m = Image.new("1", (c1 - c0, r1 - r0), 0)
        ImageDraw.Draw(m).polygon([(x - c0, y - r0) for x, y in zip(xs, ys)], fill=1)
        mask = np.asarray(m, dtype=bool)
        patch = arr[r0:r1, c0:c1][mask]
        if patch.size < 48:  # sliver polygon — fall back to the bbox crop
            patch = arr[r0:r1, c0:c1].reshape(-1, 3)
        return patch.astype(float)

    def _surface_reason(ring, area_m2: float, compactness: float) -> str | None:
        """Classify a detection polygon as vegetation, open_field, or keep (None).

        Why: Color and texture inside the actual footprint (not its bounding box)
        distinguish roofs from grass and bare lots. Uses config thresholds so
        tuning does not require code changes.

        Returns: filter_reason string, or None if the detection should be kept.
        """
        patch = _patch_for(ring)
        if patch is None or len(patch) < 16:
            return None
        r, g, b = patch[:, 0], patch[:, 1], patch[:, 2]
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        luma_std = float(luma.std())
        # Excess green (trees / irrigated lawn). A green METAL ROOF is also green,
        # so being green is not enough: roofs are planar (strong lit/shadow faces →
        # high luma contrast) with compact regular outlines, while canopy/lawn is
        # low-contrast and blobby. Only tag vegetation when it also LOOKS like it.
        green = (g - np.maximum(r, b)) > 8
        if float(green.mean()) > config.VEG_GREEN_FRAC:
            looks_like_canopy = (
                luma_std < config.VEG_MAX_LUMA_STD
                or compactness < 0.40
                or area_m2 < 30.0
            )
            if looks_like_canopy:
                return "vegetation"
        # Earth / dry grass / dirt: brown-tan OR muted green-brown, not roof gray/white/red.
        # Brown-tan: R ≥ G ≥ B with some chroma; dry grass: G≈R > B.
        earth = (
            ((r >= g - 8) & (g >= b - 5) & (r - b > 12) & (r < 210))  # brown / tan dirt
            | ((g >= r - 10) & (g > b + 8) & (r > 40) & (g < 180))  # dull vegetation
        )
        # Uniform open field / bare lot: earth-toned AND low texture.
        if float(earth.mean()) > config.FIELD_EARTH_FRAC and luma_std < config.FIELD_MAX_LUMA_STD:
            return "open_field"
        # Very smooth patches that aren't bright (not white roofs) — often pasture.
        if luma_std < config.FIELD_MAX_LUMA_STD * 0.55 and float(luma.mean()) < 140:
            if float(earth.mean()) > config.FIELD_EARTH_FRAC * 0.85:
                return "open_field"
        return None

    clat = blng = crad = None
    if center and len(center) == 2 and radius_m:
        clat, blng = center
        crad = radius_m

    def _inside_square(ring) -> bool:
        """Keep if any vertex is in the square (center ± radius), or the centroid is."""
        if crad is None:
            return True
        pad = crad * 1.12  # keep edge roofs that sit on the dashed boundary

        def _in(lon: float, lat: float) -> bool:
            # Approximate meters per degree at this latitude (WGS84 flat-earth).
            dx = abs((lon - blng) * 111320.0 * math.cos(math.radians(clat)))
            dy = abs((lat - clat) * 111320.0)
            return dx <= pad and dy <= pad

        if any(_in(p[0], p[1]) for p in ring):
            return True
        cx = sum(p[0] for p in ring) / len(ring)
        cy = sum(p[1] for p in ring) / len(ring)
        return _in(cx, cy)

    def _exterior_rings(geometry: dict | None) -> list:
        """Exterior rings for Polygon or MultiPolygon GeoJSON (list of [lon, lat])."""
        if not geometry:
            return []
        gtype = geometry.get("type")
        coords = geometry.get("coordinates") or []
        if gtype == "Polygon" and coords:
            return [coords[0]]
        if gtype == "MultiPolygon":
            return [poly[0] for poly in coords if poly]
        return []

    for f in features:
        rings = _exterior_rings(f.get("geometry"))
        if not rings:
            continue
        if not any(_inside_square(ring) for ring in rings):
            f["properties"]["filter_reason"] = "outside_circle"
            continue
        area_m2, compact = scan_store.metrics(shape(f["geometry"]))
        # Tag if any part looks like vegetation / open field (MultiPolygon roofs).
        reason = None
        for ring in rings:
            reason = _surface_reason(ring, area_m2, compact)
            if reason:
                break
        if reason:
            f["properties"]["filter_reason"] = reason


def _revalidate_confirmed_in_bbox(con, *, img: bytes, bbox: tuple[float, float, float, float]) -> dict:
    """Auto-reject confirmed buildings in bbox that fail image / geometry filters.

    Why: Overnight island sweeps should clean obvious false positives already marked
    confirmed (vegetation, open field, impossible size/shape) using the same imagery
    as the scan — without deleting roofs merely because SAM missed them this pass.

    Returns: ``{rejected: int, by_reason: {reason: count}}``.
    Side effects: Updates matching detection rows to ``rejected`` with filter_reason.
    """
    west, south, east, north = bbox
    confirmed = scan_store.query_detections(con, "confirmed", bbox)
    if not confirmed:
        return {"rejected": 0, "by_reason": {}}

    features: list[dict] = []
    for feat in confirmed:
        props = dict(feat.get("properties") or {})
        # Revalidation judges the current image and geometry only — never a stale
        # filter_reason left over from an earlier reject/scan tag.
        props["filter_reason"] = None
        features.append({"type": "Feature", "geometry": feat["geometry"], "properties": props})

    # No circle clip — these are already confirmed; only surface + size/shape matter.
    _tag_image_filters(features, img, bbox, None, None)

    pairs: list[tuple[int, str]] = []
    for feat in features:
        props = feat["properties"]
        det_id = props.get("id")
        if det_id is None:
            continue
        geom = shape(feat["geometry"])
        area_m2, compact = scan_store.metrics(geom)
        tagged = props.get("filter_reason")
        # Ignore outside_circle if somehow set — not a reason to drop confirmed stock.
        if tagged == "outside_circle":
            tagged = None
        reason = scan_store._auto_filter_reason(area_m2, compact, tagged)
        if reason:
            pairs.append((int(det_id), reason))

    return scan_store.reject_with_reasons(con, pairs)


def _run_model(name: str, tile: models.Tile, body: ScanIn) -> dict:
    """Scan one tile with one model; tag image-level filter reasons. Raises HTTPException.

    Why: Centralizes model dispatch and error translation so /api/scan and tests
    share one code path.

    Inputs:
        name — model id from registry (sam3, yolo, …)
        tile — imagery + bbox wrapper for models/
        body — original ScanIn (for circle filter params)

    Returns: GeoJSON FeatureCollection dict from the model, with filter_reason tags.

    Depends on: models.get_model(), CV-Scan-Satellite at config.CVSCAN_API_URL.

    Raises: HTTP 400 (bad model), 502 (CV-Scan down), 500 (model runtime error).
    """
    try:
        fc = models.get_model(name).scan(tile)
    except ValueError as e:  # unknown model name
        raise HTTPException(400, str(e)) from e
    except requests.RequestException as e:
        raise HTTPException(
            502,
            api_security.upstream_detail(
                "Segmentation unavailable. Start the model service and check its local weights.",
                f"CV-Scan at {config.CVSCAN_API_URL} — start it"
                f" (npm run dev:model or configure CVSCAN_API_URL). Detail: {e}",
            ),
        ) from e
    except Exception as e:  # noqa: BLE001 — surface model errors to the UI
        raise HTTPException(
            500, api_security.upstream_detail(f"{name} failed.", str(e))
        ) from e

    _tag_image_filters(fc["features"], tile.image, tile.bbox, body.center, body.radius_m)
    return fc


# --- Live Scan (Esri imagery → SAM/YOLO → filter → SQLite pending) ----------
# Same path the map "Scan" button and overnight batch scripts call.

@app.post("/api/scan", dependencies=EXPENSIVE)
def scan(body: ScanIn) -> dict:
    """Live CV scan, run on the request thread.

    Kept blocking for the overnight batch scripts and the tests, which want the
    result in hand before the next call. Interactive clients should prefer
    POST /api/jobs/scan, which returns a ticket instead of holding the request
    open for ~30 seconds.
    """
    return _scan_sync(body)


def _scan_sync(body: ScanIn) -> dict:
    """Live CV scan of a circular/bbox area.

    Why: This is the main workflow — reviewer selects an area, we fetch imagery,
    run the chosen model, filter obvious false positives, and save survivors for QA.

    Fetches one high-resolution georeferenced Esri image of the whole area (the
    export endpoint 500s on tiny extents, so we keep it large) and runs the chosen
    footprint model. Pixels map linearly to lon/lat, and every model georeferences
    through the same code path (models/base.py), so outputs are directly comparable.

    `model` selects the footprint model (default sam3).

    Every detection is considered: obvious non-buildings (too small, not compact,
    vegetation, outside the circle, duplicate of an existing detection) are skipped
    and not stored; the rest are stored as pending (or confirmed when
    `auto_confirm` is set) and returned as this response's `features`.

    Returns: GeoJSON FeatureCollection of kept features plus scan_id and count stats.

    Side effects: Writes scan row + detections to SQLite via scan_store.persist_scan.
    """
    if len(body.bbox) != 4:
        raise HTTPException(400, "bbox must be [west, south, east, north]")
    west, south, east, north = body.bbox
    if west >= east or south >= north:
        raise HTTPException(
            400, "bbox must have west < east and south < north (got an inverted or empty extent)"
        )
    api_security.check_scan_bbox((west, south, east, north))
    requested = (west, south, east, north)
    city = city_geometry.boundary(areas.current_area().boundary_path)
    scope = city.intersection(city_geometry.box(*requested))
    if not city_geometry.polygons(scope):
        raise HTTPException(422, "Scan extent must intersect Ann Arbor city limits.")
    imagery_bbox, (w, h) = city_geometry.imagery_window(requested)
    try:
        img = fetch_scan_image(imagery_bbox, (w, h))
    except requests.RequestException as e:
        raise HTTPException(502, "Could not fetch satellite imagery.") from e
    tile = models.Tile(image=img, bbox=imagery_bbox, size=(w, h))
    name = body.model_name()
    raw_features = list(city_geometry.clip_features(_run_model(name, tile, body)["features"], scope))
    keep_status = "confirmed" if body.auto_confirm else "pending"

    # Persist survivors — one SQLite transaction per request, committed before return.
    con = scan_store.connect()
    try:
        stored = scan_store.persist_scan(
            con,
            model=name,
            bbox=(west, south, east, north),
            center=tuple(body.center) if body.center and len(body.center) == 2 else None,
            radius_m=body.radius_m,
            features=raw_features,
            default_status=keep_status,
            allow_redetect=body.allow_redetect,
            actor="scan",
            coverage_geometry=scope,
            model_version=models.model_version(name),
        )
        revalidated = {"rejected": 0, "by_reason": {}}
        if body.revalidate_confirmed:
            try:
                revalidated = _revalidate_confirmed_in_bbox(
                    con,
                    img=tile.image,
                    bbox=tile.bbox,
                )
            except Exception as exc:  # noqa: BLE001 — scan already committed; do not 500
                print(f"[review_api] revalidate_confirmed failed after persist_scan: {exc!r}")
                revalidated = {
                    "rejected": 0,
                    "by_reason": {},
                    "error": f"revalidation skipped: {exc}",
                }
    finally:
        con.close()

    # Response: survivors for this scan (pending for review, or confirmed when
    # auto_confirm), each with its DB id. Same top-level shape as before.
    kept: list[dict] = []
    for f, meta in zip(raw_features, stored["ids"]):
        if meta["status"] != keep_status:
            continue
        f["properties"].update(
            id=meta["id"],
            status=keep_status,
            area_m2=meta["area_m2"],
            compactness=meta["compactness"],
            lat=meta["lat"],
            lng=meta["lng"],
            scan_id=stored["scan_id"],
            object_id=len(kept) + 1,
        )
        f["properties"].setdefault("stratum", "")
        kept.append(f)

    return {
        "type": "FeatureCollection",
        "features": kept,
        "crs": tile.crs,
        "engine": name,
        "model": name,
        "count": len(kept),
        "scan_id": stored["scan_id"],
        "stored": stored["counts"],  # {pending, confirmed, skipped, by_reason}
        "revalidated": revalidated,
    }


# --- Persisted scan detections: review + query + coverage -------------------

class BatchDecisionIn(BaseModel):
    """Request body for POST /api/detections/confirm-batch.

    Why: Reviewers often accept or reject many footprints at once ("Accept all"
    in a scan circle). One endpoint avoids N separate HTTP calls.

    Fields:
        ids — detection primary keys from scan_store
        status — confirmed (default), rejected, or pending (batch undo)
    """

    ids: list[int]
    status: str = "confirmed"  # confirmed | rejected | pending
    expected_revisions: dict[str,str] | None = None


class MergeDetectionsIn(BaseModel):
    """Request body for POST /api/detections/merge.

    Why: Models sometimes split one roof into overlapping polygons; reviewers
    union them into a single building outline.

    Fields:
        ids — two or more detection ids to merge (lowest id survives)
    """

    ids: list[int]
    expected_revisions: dict[str, str] | None = None


def _parse_bbox(bbox: str | None) -> tuple[float, float, float, float] | None:
    """Parse a comma-separated west,south,east,north query string into floats.

    Why: GET /api/detections accepts ?bbox= for map viewport filtering.

    Returns: Four-float tuple, or None if bbox is omitted.

    Raises: HTTP 400 if the string is not four valid numbers.
    """
    if not bbox:
        return None
    try:
        w, s, e, n = (float(v) for v in bbox.split(","))
        return (w, s, e, n)
    except ValueError:
        raise HTTPException(400, "bbox must be 'west,south,east,north'") from None


def _decide(det_id: int, status: str, *, actor: str = scan_store.DEFAULT_ACTOR, revision: str | None = None) -> dict:
    """Update one live-scan detection's review status in the database.

    Why: confirm, reject, and restore endpoints share identical open/update/close logic.

    Inputs:
        det_id — scan_store detection id
        status — pending | confirmed | rejected
        actor — reviewer label stored on detection_event (from X-Reviewer)

    Returns: Whatever scan_store.set_status returns (updated row metadata).

    Raises: HTTP 404 if the id does not exist.
    """
    con = scan_store.connect()
    try:
        with con.transaction():
            if revision is not None: attribute_table.guard(con, [det_id], {str(det_id): revision})
            result = scan_store.set_status(con, det_id, status, actor=actor)
            if revision is not None:
                result["revision"] = con.execute("SELECT xmin::text AS revision FROM detection WHERE id=%s", (det_id,)).fetchone()["revision"]
            return result
    except KeyError:
        raise HTTPException(404, f"unknown detection id {det_id}") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        con.close()


@app.get("/api/detections", dependencies=SENSITIVE_READ)
def detections(status: str | None = None, bbox: str | None = None) -> dict:
    """Stored detections as GeoJSON (WGS84), filterable by review status and bbox.

    Why: The map loads pending/confirmed/rejected layers from here on pan/zoom.

    Query params:
        status — optional filter (pending, confirmed, rejected, …)
        bbox — optional "west,south,east,north" viewport clip

    status=confirmed is the accumulating final building layer.

    Returns: GeoJSON FeatureCollection + count.
    """
    if status and status not in scan_store.REVIEW_STATUSES:
        raise HTTPException(400, f"status must be one of {list(scan_store.REVIEW_STATUSES)}")
    con = scan_store.connect()
    try:
        features = scan_store.query_detections(con, status, _parse_bbox(bbox))
    finally:
        con.close()
    return {"type": "FeatureCollection", "features": features, "count": len(features)}


@app.get("/api/detections/table", dependencies=SENSITIVE_READ)
def detection_table(
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=1000000),
    status: str | None = None, bbox: str | None = None,
    ids: str | None = None, exact_id: int | None = Query(default=None, ge=1),
    sort: str = "id", direction: str = "asc",
) -> dict:
    """Validate viewport, selection and sort filters before reading footprint attributes."""
    if sort not in attribute_table.SORTS or direction not in ("asc", "desc"):
        raise HTTPException(400, "Unsupported sort column or direction")
    if status and status not in scan_store.REVIEW_STATUSES:
        raise HTTPException(400, "Unsupported status")
    selected = None
    if ids is not None:
        try:
            selected = [int(i) for i in ids.split(",")] if ids else []
            if len(selected) > 500 or any(i < 1 for i in selected): raise ValueError()
        except ValueError:
            raise HTTPException(400, "Supply at most 500 positive footprint IDs") from None
    parsed_bbox = _parse_bbox(bbox)
    if parsed_bbox and (not all(math.isfinite(v) for v in parsed_bbox) or not -180 <= parsed_bbox[0] < parsed_bbox[2] <= 180 or not -90 <= parsed_bbox[1] < parsed_bbox[3] <= 90):
        raise HTTPException(400, "bbox must be a finite WGS84 extent with west < east and south < north")
    with scan_store.connect() as con:
        return attribute_table.page(con, limit=limit, offset=offset, status=status,
            bbox=parsed_bbox, ids=selected, exact_id=exact_id, sort=sort, direction=direction)


@app.get("/api/detections/summary", dependencies=SENSITIVE_READ)
def detection_summary(status: str = "pending") -> dict:
    """Queue rows for one review status, without polygon geometry.

    Why: The review list needs every pending building. The map does not — it
    draws polygons for the viewport. Skipping ``ST_AsGeoJSON`` keeps the list
    small enough to load with the page.
    """
    if status not in scan_store.REVIEW_STATUSES:
        raise HTTPException(400, f"status must be one of {list(scan_store.REVIEW_STATUSES)}")
    con = scan_store.connect()
    try:
        rows = scan_store.query_detection_summaries(con, status)
    finally:
        con.close()
    return {"rows": rows, "count": len(rows)}


@app.get("/api/detections/{det_id}/history", dependencies=SENSITIVE_READ)
def detection_history(det_id: int) -> dict:
    """Everything that has ever happened to one detection, oldest first.

    Why: "This building is gone — who removed it and why?" used to be
    unanswerable. Each entry records the status transition, the reason, the actor,
    and for merges the outline the footprint had beforehand.
    """
    con = scan_store.connect()
    try:
        row = con.execute(
            "SELECT review_status, filter_reason, superseded_by FROM detection WHERE id=%s",
            (det_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, f"unknown detection id {det_id}")
        return {
            "detection_id": det_id,
            "review_status": row["review_status"],
            "filter_reason": row["filter_reason"],
            "superseded_by": row["superseded_by"],
            "events": scan_store.detection_history(con, det_id),
        }
    finally:
        con.close()


@app.get("/api/detection-events", dependencies=SENSITIVE_READ)
def detection_events(limit: int = 100, action: str | None = None) -> dict:
    """Recent audit events across the shared detection_event table.

    Why: Database page activity feed for collaborators on one project.
    """
    if limit < 1 or limit > 500:
        raise HTTPException(400, "limit must be between 1 and 500")
    con = scan_store.connect()
    try:
        events = scan_store.recent_detection_events(con, limit=limit, action=action)
    finally:
        con.close()
    return {"events": events, "count": len(events)}


@app.get("/api/review-activity", dependencies=SENSITIVE_READ)
def shared_review_activity(
    limit: int = 50,
    actor: str | None = None,
    actors: list[str] | None = Query(default=None),
    before_time: datetime | None = None,
    before_key: str | None = None,
) -> dict:
    """Shared reviewer activity, including saved section and community marks."""
    if not 1 <= limit <= 500:
        raise HTTPException(400, "limit must be between 1 and 500")
    if actor is not None and (not actor.strip() or len(actor) > 120):
        raise HTTPException(400, "actor must be a reviewer name of 1 to 120 characters")
    if actors is not None and (
        actor is not None or not 1 <= len(actors) <= 10
        or any(not value.strip() or len(value) > 120 for value in actors)
    ):
        raise HTTPException(400, "supply either actor or up to 10 reviewer names in actors")
    if (before_time is None) != (before_key is None):
        raise HTTPException(400, "before_time and before_key must be supplied together")
    if before_key is not None and (not before_key or len(before_key) > 240):
        raise HTTPException(400, "invalid activity page marker")
    if before_time is not None and before_time.tzinfo is None:
        raise HTTPException(400, "before_time must include a timezone")
    con = scan_store.connect()
    try:
        return review_activity.read_activity(
            con, limit=limit, actor=actor, actors=actors,
            before_time=before_time, before_key=before_key,
        )
    finally:
        con.close()


def _confirmed_export_records(features: list[dict]) -> tuple[list[dict], list]:
    """Build stable export rows + shapely geometries from confirmed detection features.

    Returns (records, geoms) where each record has OBJECTID, det_id, model, scores,
    scan_id, lng, lat — same columns as Download JSON / GPKG / CSV exports.
    """
    features = sorted(features, key=lambda f: int((f.get("properties") or {}).get("id") or 0))
    records: list[dict] = []
    geoms = []
    for i, f in enumerate(features, start=1):
        props = f.get("properties") or {}
        geom = shape(f["geometry"])
        geoms.append(geom)
        lng = props.get("lng")
        lat = props.get("lat")
        if lng is None or lat is None:
            c = geom.centroid
            lng, lat = c.x, c.y
        status = props.get("status") or props.get("review_status") or "confirmed"
        records.append(
            {
                "OBJECTID": i,
                "det_id": props.get("id"),
                "review_status": status,
                "model": props.get("model"),
                "confidence": props.get("confidence"),
                "area_m2": props.get("area_m2"),
                "compactness": props.get("compactness"),
                "scan_id": props.get("scan_id"),
                "lng": float(lng),
                "lat": float(lat),
            }
        )
    return records, geoms


@app.get("/api/detections/export/confirmed.gpkg", dependencies=SENSITIVE_READ)
def export_confirmed_gpkg() -> Response:
    """Confirmed buildings as a GeoPackage — drag into ArcGIS Pro (Add Data).

    Why: GIS analysts need a standard file format, not just GeoJSON in the browser.

    Layer confirmed_buildings uses UTM zone 17N (EPSG:32617).
    Fields include OBJECTID, GPS centroids (lng/lat), plus detector metadata.

    Returns: Binary .gpkg attachment download.

    Raises: HTTP 404 if no confirmed buildings exist yet.
    """
    return _export_confirmed_gpkg_response()


@app.get("/api/detections/export/confirmed.gdb.zip", dependencies=SENSITIVE_READ)
def export_confirmed_gdb_zip() -> Response:
    """Confirmed buildings as a zipped File Geodatabase (Esri-native For ArcGIS).

    Why: ArcGIS Pro Add Data prefers ``.gdb`` over GeoPackage for some workflows.
    Built with GDAL OpenFileGDB (write support GDAL ≥ 3.6), reprojected to the
    current area's metric CRS (UTM), MultiPolygon layer, zipped for HTTP.

    Returns: ``application/zip`` attachment ``{area}_footprints_full_{date}.gdb.zip``.

    Raises: 404 if empty; 503 if OpenFileGDB write is unavailable; 500 on conversion errors.
    """
    return _export_confirmed_gdb_response()


@app.get("/api/detections/export/confirmed", dependencies=SENSITIVE_READ)
def export_confirmed_by_format(format: str = "gpkg") -> Response:
    """Confirmed buildings export with ``?format=geojson|gpkg|gdb``.

    ``gdb`` returns a zipped File Geodatabase (For ArcGIS). ``gpkg`` and the
    legacy ``/confirmed.gpkg`` path stay labeled GeoPackage — not "For ArcGIS".
    """
    fmt = (format or "gpkg").strip().lower()
    if fmt in ("gpkg", "geopackage"):
        return _export_confirmed_gpkg_response()
    if fmt in ("gdb", "filegdb", "filegeodatabase", "gdb.zip"):
        return _export_confirmed_gdb_response()
    if fmt in ("geojson", "json"):
        return _export_confirmed_geojson_response()
    if fmt in ("csv",):
        return export_confirmed_csv()
    raise HTTPException(
        400,
        "format must be one of: geojson, gpkg, gdb (File Geodatabase for ArcGIS), csv",
    )


def _load_confirmed_export() -> tuple[list[dict], list]:
    """Read confirmed footprints for a full export rather than using a viewport-limited browser layer."""
    con = scan_store.connect()
    try:
        features = scan_store.query_detections(con, "confirmed", None)
    finally:
        con.close()
    if not features:
        raise HTTPException(404, "No confirmed buildings to export")
    return _confirmed_export_records(features)


def _export_confirmed_gpkg_response() -> Response:
    """Build a downloadable GeoPackage and return its binary contents."""
    records, geoms = _load_confirmed_export()
    gdf = gpd.GeoDataFrame(records, geometry=geoms, crs=config.WGS84).to_crs(config.METRIC_CRS)

    fd, path = tempfile.mkstemp(suffix=".gpkg")
    os.close(fd)
    try:
        gdf.to_file(path, driver="GPKG", layer="confirmed_buildings")
        with open(path, "rb") as fh:
            data = fh.read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return Response(
        content=data,
        media_type="application/geopackage+sqlite3",
        headers={
            "Content-Disposition": (
                f'attachment; filename="ann_arbor_confirmed_buildings_{stamp}.gpkg"'
            )
        },
    )


def _export_confirmed_geojson_response() -> Response:
    """Build a confirmed-building GeoJSON download with stable export fields."""
    records, geoms = _load_confirmed_export()
    features = []
    for rec, geom in zip(records, geoms):
        features.append(
            {
                "type": "Feature",
                "properties": rec,
                "geometry": mapping(geom),
            }
        )
    body = {
        "type": "FeatureCollection",
        "features": features,
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
    }
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return Response(
        content=json.dumps(body),
        media_type="application/geo+json",
        headers={
            "Content-Disposition": (
                f'attachment; filename="ann_arbor_confirmed_buildings_{stamp}.geojson"'
            )
        },
    )


def _export_confirmed_gdb_response() -> Response:
    """Build a zipped File Geodatabase using the bundled GDAL writer."""
    records, geoms = _load_confirmed_export()
    try:
        data, filename, skipped = confirmed_export.build_confirmed_gdb_zip(records, geoms)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    except RuntimeError as e:
        msg = str(e)
        if "not available" in msg.lower():
            raise HTTPException(503, msg) from e
        print(f"[review_api] gdb export failed: {e}")
        raise HTTPException(500, "File Geodatabase conversion failed.") from e
    except Exception as e:
        print(f"[review_api] gdb export failed: {e}")
        raise HTTPException(500, "File Geodatabase conversion failed.") from e
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if skipped:
        # ArcGIS users can compare feature count to confirmed total in the UI.
        headers["X-Export-Skipped"] = str(skipped)
    return Response(
        content=data,
        media_type="application/zip",
        headers=headers,
    )


CONFIRMED_CSV_COLUMNS = (
    "OBJECTID",
    "det_id",
    "model",
    "confidence",
    "area_m2",
    "compactness",
    "scan_id",
    "lng",
    "lat",
)


@app.get("/api/detections/export/confirmed.csv", dependencies=SENSITIVE_READ)
def export_confirmed_csv() -> Response:
    """Download confirmed buildings as CSV (tabular columns only, no geometry).

    Why: Spreadsheet users and the Database page need the same export shape as
    GeoPackage/JSON without loading GeoJSON into GIS.

    Returns: text/csv attachment with OBJECTID, det_id, model, scores, lng, lat.

    Raises: HTTP 404 if no confirmed buildings exist yet.
    """
    records, _ = _load_confirmed_export()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CONFIRMED_CSV_COLUMNS)
    for row in records:
        writer.writerow([row[k] for k in CONFIRMED_CSV_COLUMNS])
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition": (
                f'attachment; filename="ann_arbor_confirmed_buildings_{stamp}.csv"'
            )
        },
    )


class ImportConfirmedIn(BaseModel):
    """Request body for POST /api/detections/import.

    ``collection`` must match Download JSON / GPKG export shape
    (FeatureCollection with det_id, model, scores, geometry, …).
    ``mode`` is merge (upsert by global det_id) or overwrite (initialize an empty detections table).
    ``confirm_overwrite`` acknowledges overwrite mode, which requires an empty detections table.
    """

    collection: dict
    mode: str = "merge"  # merge | overwrite
    confirm_overwrite: bool = False
    expected_revisions: dict[str,str] | None = None


class ImportCheckIn(BaseModel):
    """Detection IDs whose revisions the client needs before a merge."""
    ids: list[int] = Field(max_length=100000)


@app.post("/api/detections/import-check", dependencies=SENSITIVE_READ)
def import_revision_check(body: ImportCheckIn) -> dict:
    """Read current revisions for existing IDs so a stale import can be rejected."""
    if any(i < 1 for i in body.ids): raise HTTPException(400, "IDs must be positive")
    with scan_store.connect() as con:
        rows = con.execute("SELECT id, xmin::text AS revision FROM detection WHERE id=ANY(%s)", (body.ids,)).fetchall()
    return {"revisions": {str(r["id"]):r["revision"] for r in rows}}


@app.post("/api/detections/import", dependencies=PROTECTED)
def import_confirmed(body: ImportConfirmedIn, actor: str = Depends(_actor_from_header)) -> dict:
    """Import a confirmed-buildings FeatureCollection from Download JSON.

    Why: Fresh clones have an empty DB; reviewers can restore shared progress
    from another machine's ``confirmed_buildings_*.geojson`` export.

    Merge keys on global ``detection.id`` (``det_id`` in the export) — that id is
    the table primary key, not unique only within a scan.
    """
    if body.mode not in ("merge", "overwrite"):
        raise HTTPException(400, 'mode must be "merge" or "overwrite"')
    if body.mode == "overwrite" and not body.confirm_overwrite:
        raise HTTPException(
            400,
            'overwrite requires confirm_overwrite=true and an empty detections table',
        )
    features = body.collection.get("features") if isinstance(body.collection, dict) else None
    api_security.check_import_size(len(features) if isinstance(features, list) else 0)
    for feature in features if isinstance(features, list) else []:
        if isinstance(feature, dict) and isinstance(feature.get("geometry"), dict):
            api_security.check_geometry_size(feature["geometry"])
    import import_confirmed as imp  # noqa: PLC0415

    try:
        rows = imp.parse_confirmed_export(body.collection)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    con = scan_store.connect()
    try:
        result = imp.import_confirmed_detections(con, rows, body.mode, actor=actor, expected_revisions=body.expected_revisions)  # type: ignore[arg-type]
        result["stats"] = scan_store.stats(con)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        con.close()
    return result


@app.post("/api/detections/{det_id}/confirm", dependencies=PROTECTED)
def confirm_detection(
    det_id: int, actor: str = Depends(_actor_from_header), revision: str | None = Header(default=None, alias="If-Match")
) -> dict:
    """Mark one detection as a real building (reviewer approved).

    Why: Single-click confirm in the map UI.

    Path param: det_id — detection primary key.
    Header: X-Reviewer — optional person label for detection_event.actor.

    Returns: Updated detection record from scan_store.set_status.
    """
    return _decide(det_id, "confirmed", actor=actor, revision=revision)


@app.post("/api/detections/{det_id}/reject", dependencies=PROTECTED)
def reject_detection(
    det_id: int, actor: str = Depends(_actor_from_header), revision: str | None = Header(default=None, alias="If-Match")
) -> dict:
    """Mark one detection as a false positive (not a building).

    Why: Single-click reject in the map UI.

    Path param: det_id — detection primary key.
    Header: X-Reviewer — optional person label for detection_event.actor.

    Returns: Updated detection record from scan_store.set_status.
    """
    return _decide(det_id, "rejected", actor=actor, revision=revision)


@app.post("/api/detections/{det_id}/restore", dependencies=PROTECTED)
def restore_detection(
    det_id: int, actor: str = Depends(_actor_from_header), revision: str | None = Header(default=None, alias="If-Match")
) -> dict:
    """Back to pending — undoes reject / erase mistakes."""
    return _decide(det_id, "pending", actor=actor, revision=revision)


@app.post("/api/detections/confirm-batch", dependencies=PROTECTED)
def confirm_batch(
    body: BatchDecisionIn, actor: str = Depends(_actor_from_header)
) -> dict:
    """Decide many at once. status defaults to confirmed ("Accept all"); rejected and
    pending are allowed too, so "Reject all" and batch-undo ride the same endpoint."""
    if body.status not in ("confirmed", "rejected", "pending"):
        raise HTTPException(400, "status must be confirmed | rejected | pending")
    api_security.check_batch_ids(body.ids)
    if not body.ids:
        return {"updated": 0, "status": body.status}
    con = scan_store.connect()
    try:
        with con.transaction():
            attribute_table.guard(con, body.ids, body.expected_revisions)
            n = scan_store.set_status_batch(con, body.ids, body.status, actor=actor)
            revisions = {str(r["id"]):r["revision"] for r in con.execute("SELECT id, xmin::text AS revision FROM detection WHERE id=ANY(%s)",(body.ids,)).fetchall()} if body.expected_revisions is not None else None
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        con.close()
    return {"updated": n, "status": body.status, **({"revisions": revisions} if revisions is not None else {})}


class EraseIdsIn(BaseModel):
    """Validate selected building IDs and the event IDs needed for an exact undo."""
    ids: list[int]
    expected_revisions: dict[str, str] | None = None


@app.post("/api/detections/erase", dependencies=PROTECTED)
def erase_selected(body: EraseIdsIn, actor: str = Depends(_actor_from_header)) -> dict:
    """Reject explicitly selected footprints and return the audit records needed to undo the change."""
    api_security.check_batch_ids(body.ids)
    with scan_store.connect() as con:
        try:
            with con.transaction():
                attribute_table.guard(con, body.ids, body.expected_revisions)
                return scan_store.erase_detections(con, body.ids, actor=actor)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


@app.post("/api/detections/undo-erase", dependencies=PROTECTED)
def undo_erased(body: EraseIdsIn, actor: str = Depends(_actor_from_header)) -> dict:
    """Restore the prior statuses recorded by an erase without overwriting later reviewer decisions."""
    api_security.check_batch_ids(body.ids)
    with scan_store.connect() as con:
        try:
            return scan_store.undo_erase(con, body.ids, actor=actor)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc


class EraseCircleIn(BaseModel):
    """Request body for POST /api/detections/erase-circle.

    Why: Reviewers can bulk-reject everything inside a drawn circle (e.g. clear a
    bad scan area) without clicking each polygon.

    Fields:
        center — [lat, lng] of circle center
        radius_m — radius in meters (must be positive)
    """

    center: list[float]  # [lat, lng]
    radius_m: float


@app.post("/api/detections/erase-circle", dependencies=PROTECTED)
def erase_circle(
    body: EraseCircleIn, actor: str = Depends(_actor_from_header)
) -> dict:
    """Reject all pending/confirmed footprints whose centroid is inside the circle.

    Why: Faster than batch-reject when a whole scan window was wrong.

    Side effects: Updates matching rows in scan_store to rejected.

    Returns: Counts from scan_store.erase_in_circle.
    """
    if len(body.center) != 2:
        raise HTTPException(400, "center must be [lat, lng]")
    if body.radius_m <= 0:
        raise HTTPException(400, "radius_m must be positive")
    api_security.check_erase_radius(body.radius_m)
    con = scan_store.connect()
    try:
        return scan_store.erase_in_circle(
            con, (body.center[0], body.center[1]), body.radius_m, actor=actor
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        con.close()


@app.post("/api/scans/{scan_id}/undo", dependencies=PROTECTED)
def undo_scan(
    scan_id: int, actor: str = Depends(_actor_from_header)
) -> dict:
    """Undo one persisted scan: drop its untouched detections and coverage footprint.

    Why: Pair with circle erase Undo on the map — reversing an accidental scan
    without a separate soft-delete status for whole scans.

    Side effects: Deletes pending or initially auto-confirmed detections for
    ``scan_id`` (and their events), then the ``scanned_area`` row. Refuses with
    400 if any of those detections have later review or edit history.

    Returns: ``{scan_id, removed_detections, removed_scanned_area}``.
    """
    con = scan_store.connect()
    try:
        return scan_store.undo_scan(con, scan_id, actor=actor)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        con.close()


def _bbox_image_size(bbox: tuple[float, float, float, float]) -> tuple[int, int]:
    """Compute Esri export width/height for a bbox at configured ground resolution.

    Why: /api/paint fetches a small crop around a click; this mirrors /api/scan's
    aspect-preserving pixel math so georeferencing stays aligned.

    Inputs: bbox — (west, south, east, north) in WGS84.

    Returns: (width, height) pixel dimensions, clamped to SCAN_MAX_PX and minimum 256.
    """
    west, south, east, north = bbox
    midlat = (south + north) / 2.0
    deg_w = east - west
    deg_h = north - south
    px_per_deg = 111320.0 * math.cos(math.radians(midlat)) / config.SCAN_TARGET_MPP
    w = round(deg_w * px_per_deg)
    h = round(deg_h * px_per_deg)
    longest = max(w, h, 1)
    if longest > config.SCAN_MAX_PX:
        s = config.SCAN_MAX_PX / longest
        w, h = round(w * s), round(h * s)
    return max(256, w), max(256, h)


def _circle_bbox(lat: float, lng: float, radius_m: float) -> tuple[float, float, float, float]:
    """Convert a center point + radius into a square bounding box in degrees.

    Why: Esri export needs a rectangular extent; we approximate meters to degrees
    at the click latitude so the crop is roughly circular on the ground.

    Returns: (west, south, east, north) enclosing the circle.
    """
    dlat = radius_m / 111320.0
    dlng = radius_m / (111320.0 * math.cos(math.radians(lat)))
    return (lng - dlng, lat - dlat, lng + dlng, lat + dlat)


def _best_feature_at_click(features: list[dict], lat: float, lng: float, max_dist_m: float = 35.0):
    """Prefer the smallest polygon containing the click; else nearest within max_dist_m.

    Why: SAM returns many segments in a paint window; the reviewer clicked one roof —
    we pick the most likely match (nested buildings: smallest containing polygon wins).

    Inputs:
        features — model output GeoJSON features
        lat, lng — click location (WGS84)
        max_dist_m — fallback search radius if click misses all polygons

    Returns: Best matching feature dict, or None.

    Depends on: pyproj for metric distance (current area's metric CRS — this is
    a second, independent transformer from scan_store.py's; both must track the
    current area or a paint click in Ann Arbor would measure distances in
    ann_arbor's UTM zone).
    """
    from shapely.geometry import Point  # noqa: PLC0415
    from pyproj import Transformer  # noqa: PLC0415
    from shapely.ops import transform as shp_transform  # noqa: PLC0415

    pt = Point(lng, lat)
    containing: list[tuple[float, dict]] = []
    nearest_f = None
    nearest_d = float("inf")
    to_m = Transformer.from_crs(
        config.WGS84, areas.current_area().metric_crs, always_xy=True
    ).transform
    pt_m = shp_transform(to_m, pt)

    for f in features:
        try:
            g = shape(f["geometry"])
        except Exception:  # noqa: BLE001
            continue
        if g.is_empty:
            continue
        if not g.is_valid:
            g = g.buffer(0)
        if g.contains(pt) or g.intersects(pt.buffer(1e-8)):
            containing.append((g.area, f))
            continue
        d = shp_transform(to_m, g).distance(pt_m)
        if d < nearest_d:
            nearest_d = d
            nearest_f = f
    if containing:
        containing.sort(key=lambda t: t[0])
        return containing[0][1]
    if nearest_f is not None and nearest_d <= max_dist_m:
        return nearest_f
    return None


class PaintIn(BaseModel):
    """Request body for POST /api/paint — click-to-segment one building.

    Why: When automatic scans miss a roof, reviewers click it and SAM segments
    just that structure in a small imagery window.

    Fields:
        center — [lat, lng] click location
        radius_m — imagery window radius (clamped 25–120 m server-side)
    """

    center: list[float]  # [lat, lng]
    radius_m: float = 55  # imagery window around the click


class ManualDetectionIn(BaseModel):
    """Request body for POST /api/detections/manual — save a painted or hand-drawn polygon.

    Why: /api/paint only previews; this persists the approved geometry.

    Fields:
        geometry — GeoJSON Polygon
        model — source label (default "paint")
        confidence — optional score from the model
        status — pending (review queue) or confirmed (skip queue)
    """

    geometry: dict  # GeoJSON Polygon
    model: str = "paint"
    confidence: float | None = None
    status: str = "pending"  # pending | confirmed


@app.post("/api/paint", dependencies=EXPENSIVE)
def paint(body: PaintIn) -> dict:
    """Click-to-segment, run on the request thread (see /api/jobs/paint)."""
    return _paint_sync(body)


def _paint_sync(body: PaintIn) -> dict:
    """Click-to-segment: SAM 3 on a small crop around the click; return the matching polygon.

    Does not persist — the client previews then POSTs /api/detections/manual to save.
    """
    if len(body.center) != 2:
        raise HTTPException(400, "center must be [lat, lng]")
    lat, lng = body.center
    radius = max(25.0, min(float(body.radius_m or 55), 120.0))
    if not city_geometry.boundary(areas.current_area().boundary_path).covers(city_geometry.Point(lng, lat)):
        raise HTTPException(422, "Point must be inside Ann Arbor city limits.")
    (west, south, east, north), (w, h) = city_geometry.imagery_window(_circle_bbox(lat, lng, radius))
    try:
        img = fetch_scan_image((west, south, east, north), (w, h))
    except requests.RequestException as e:
        raise HTTPException(
            502,
            api_security.upstream_detail("could not fetch satellite imagery.", str(e)),
        ) from e

    tile = models.Tile(image=img, bbox=(west, south, east, north), size=(w, h))
    try:
        fc = models.get_model("sam3").scan(tile)
    except requests.RequestException as e:
        raise HTTPException(
            502,
            api_security.upstream_detail(
                "Segmentation unavailable. Start the model service and check its local weights.",
                f"CV-Scan at {config.CVSCAN_API_URL} — start it. Detail: {e}",
            ),
        ) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(
            500, api_security.upstream_detail("paint failed.", str(e))
        ) from e

    features = list(city_geometry.clip_features(fc.get("features") or [], city_geometry.boundary(areas.current_area().boundary_path)))
    picked = _best_feature_at_click(features, lat, lng)
    if picked is None:
        raise HTTPException(
            404,
            f"no building found near click ({len(features)} candidates in window) — try a clearer roof",
        )

    props = picked.setdefault("properties", {})
    props["model"] = "paint"
    props["detector"] = "paint"
    props["status"] = "preview"
    props["lat"] = lat
    props["lng"] = lng
    geom = shape(picked["geometry"])
    area_m2, compact = scan_store.metrics(geom)
    props["area_m2"] = round(area_m2, 1)
    props["compactness"] = round(compact, 3)
    return {
        "type": "FeatureCollection",
        "features": [picked],
        "count": 1,
        "candidates": len(features),
        "model": "sam3",
    }


# --- Background scan / paint jobs -------------------------------------------
# Same work as the two endpoints above, moved off the request thread. The client
# gets a job id back in milliseconds and polls GET /api/jobs/{id} until the
# status is done or error. See job_queue.py for why.


def _submit_job(kind: str, fn) -> dict:
    """Queue background work and describe the ticket, or say why we cannot."""
    try:
        job = job_queue.submit(kind, fn)
    except job_queue.QueueFullError as e:
        raise HTTPException(429, str(e), headers={"Retry-After": "30"}) from e
    return job.public()


@app.post("/api/jobs/scan", dependencies=EXPENSIVE)
def submit_scan_job(body: ScanIn) -> dict:
    """Queue a CV scan; returns immediately with a job id to poll."""
    # Validate the cheap things now so an obviously bad request fails at submit
    # rather than 40 seconds later inside a worker.
    if len(body.bbox) != 4:
        raise HTTPException(400, "bbox must be [west, south, east, north]")
    west, south, east, north = body.bbox
    if west >= east or south >= north:
        raise HTTPException(
            400, "bbox must have west < east and south < north (got an inverted or empty extent)"
        )
    api_security.check_scan_bbox((west, south, east, north))
    return _submit_job("scan", lambda: _scan_sync(body))


@app.post("/api/jobs/paint", dependencies=EXPENSIVE)
def submit_paint_job(body: PaintIn) -> dict:
    """Queue a click-to-segment preview; returns immediately with a job id."""
    if len(body.center) != 2:
        raise HTTPException(400, "center must be [lat, lng]")
    return _submit_job("paint", lambda: _paint_sync(body))


@app.get("/api/jobs/{job_id}", dependencies=SENSITIVE_READ)
def job_status(job_id: str) -> dict:
    """Poll one job. Carries the result once done, or the failure once not.

    A failed job reports the status code it would have returned synchronously —
    502 for an unreachable segmentation backend, 404 for "no building here" — so
    the client can reuse the same error handling either way.
    """
    job = job_queue.get(job_id)
    if job is None or job.area != areas.current_area().slug:
        raise HTTPException(404, "unknown or expired job id")
    if job.status == "error":
        raise HTTPException(job.error_status, job.error or "job failed")
    return job.public()


@app.delete("/api/jobs/{job_id}", dependencies=PROTECTED)
def cancel_job(job_id: str) -> dict:
    """Cancel a job that has not started yet.

    A running scan is left alone: it is mid-fetch or mid-model, and stopping it
    there would leave a partially written scan.
    """
    job = job_queue.get(job_id)
    if job is None or job.area != areas.current_area().slug:
        raise HTTPException(404, "unknown or expired job id")
    cancelled = job_queue.cancel(job_id)
    if not cancelled:
        raise HTTPException(409, f"job is already {job.status} and cannot be cancelled")
    return {"job_id": job_id, "status": "cancelled"}


@app.get("/api/jobs", dependencies=SENSITIVE_READ)
def list_jobs(limit: int = 25) -> dict:
    """Recent jobs, oldest first — a queue view for the UI and for debugging."""
    jobs = job_queue.list_jobs(max(1, min(limit, 100)), area=areas.current_area().slug)
    return {
        "jobs": [j.public(include_result=False) for j in jobs if j.area == areas.current_area().slug],
        "max_concurrent": job_queue.MAX_CONCURRENT_JOBS,
        "max_queued": job_queue.MAX_QUEUED_JOBS,
    }


@app.post("/api/detections/manual", dependencies=PROTECTED)
def manual_detection(
    body: ManualDetectionIn, actor: str = Depends(_actor_from_header)
) -> dict:
    """Persist a painted / hand-added footprint as pending (or confirmed).

    Header: X-Reviewer — optional person label for detection_event.actor.
    """
    if body.status not in ("pending", "confirmed"):
        raise HTTPException(400, "status must be pending | confirmed")
    api_security.check_geometry_size(body.geometry)
    con = scan_store.connect()
    try:
        feat = scan_store.insert_manual_detection(
            con,
            body.geometry,
            model=(body.model or "paint").strip() or "paint",
            confidence=body.confidence,
            status=body.status,
            actor=actor,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        con.close()
    return feat


@app.post("/api/detections/merge", dependencies=PROTECTED)
def merge_detections(
    body: MergeDetectionsIn, actor: str = Depends(_actor_from_header)
) -> dict:
    """Union 2+ pending or confirmed footprints into one polygon.

    Keeps the lowest id, updates its geometry, and rejects the rest. Use when a scan
    split one building into overlapping polygons.
    """
    if len(body.ids) < 2:
        raise HTTPException(400, "merge requires at least two detection ids")
    api_security.check_batch_ids(body.ids)
    con = scan_store.connect()
    try:
        with con.transaction():
            attribute_table.guard(con, body.ids, body.expected_revisions)
            return scan_store.merge_detections(con, body.ids, actor=actor)
    except KeyError:
        raise HTTPException(404, "unknown detection id") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    finally:
        con.close()


@app.get("/api/coverage")
def coverage() -> dict:
    """Union of every scanned area (GeoJSON, WGS84).

    Why: The map draws a shaded "already scanned" overlay so reviewers avoid
    re-scanning the same ground and ca see city progress.

    Returns: FeatureCollection (one union polygon) + pct_scanned.
    """
    from shapely.geometry import mapping  # noqa: PLC0415

    con = scan_store.connect()
    try:
        cov = scan_store.coverage(con)
    finally:
        con.close()
    features = []
    if cov["scanned"] is not None:
        features.append(
            {"type": "Feature", "geometry": mapping(cov["scanned"]), "properties": {}}
        )
    return {
        "type": "FeatureCollection",
        "features": features,
        "pct_scanned": cov["pct_scanned"],
    }


@app.get("/api/coverage/remaining")
def coverage_remaining() -> dict:
    """City boundary minus scanned areas — the "not yet scanned" overlay. Shrinks toward
    empty as scans accumulate; when it's gone, the city is fully covered."""
    from shapely.geometry import mapping  # noqa: PLC0415

    con = scan_store.connect()
    try:
        cov = scan_store.coverage(con)
    finally:
        con.close()
    features = []
    if not cov["remaining"].is_empty:
        features.append(
            {"type": "Feature", "geometry": mapping(cov["remaining"]), "properties": {}}
        )
    return {
        "type": "FeatureCollection",
        "features": features,
        "pct_scanned": cov["pct_scanned"],
    }


@app.get("/api/detection-stats")
def detection_stats(light: bool = False) -> dict:
    """Live counts for the persisted scan loop: pending / confirmed / rejected,
    confirmed-not-in-Microsoft ("candidate missing", null until MS footprints are
    fetched), and % scanned.

    `light=1` returns only the status counts. Coverage and the Microsoft
    comparison each walk every geometry, so the frontend's few-second poll uses
    the light form and asks for the full numbers only when it needs to show them.
    """
    con = scan_store.connect()
    try:
        return scan_store.stats(con, light=light)
    finally:
        con.close()


# Optional image checks flag footprints and close pairs for review.

@app.get("/api/ai-review/building-checks", dependencies=SENSITIVE_READ)
def ai_building_checks(verdict: str | None = None) -> dict:
    """Return flagged confirmed footprints as GeoJSON. The optional verdict filter selects a classification."""
    valid = {"building", "not_building", "uncertain"}
    if verdict and verdict not in valid:
        raise HTTPException(400, f"verdict must be one of {sorted(valid)}")
    con = scan_store.connect()
    try:
        sql = (
            f"SELECT d.id, {db.GEOM_READ}, d.lng, d.lat, d.model, d.confidence, d.area_m2,"
            " d.review_status, c.verdict, c.reasoning, c.model AS ai_model, c.created_at"
            " FROM ai_building_check c JOIN detection d ON d.id = c.detection_id"
            " WHERE d.review_status='confirmed'"
        )
        args: list = []
        if verdict:
            sql += " AND c.verdict = %s"
            args.append(verdict)
        else:
            sql += " AND c.verdict != 'building'"
        sql += " ORDER BY CASE c.verdict WHEN 'not_building' THEN 0 ELSE 1 END, d.confidence"
        rows = con.execute(sql, args).fetchall()
    finally:
        con.close()
    features = [
        {
            "type": "Feature",
            "geometry": json.loads(r["geometry"]),
            "properties": {
                "id": r["id"],
                "lng": r["lng"],
                "lat": r["lat"],
                "model": r["model"],
                "confidence": r["confidence"],
                "area_m2": r["area_m2"],
                "status": r["review_status"],
                "verdict": r["verdict"],
                "reasoning": r["reasoning"],
                "ai_model": r["ai_model"],
                "checked_at": r["created_at"],
            },
        }
        for r in rows
    ]
    return {"type": "FeatureCollection", "features": features, "count": len(features)}


@app.get("/api/ai-review/duplicate-checks", dependencies=SENSITIVE_READ)
def ai_duplicate_checks(verdict: str | None = None) -> dict:
    """List flagged pairs whose members both still have confirmed status."""
    valid = {"same_building", "different_buildings", "uncertain"}
    if verdict and verdict not in valid:
        raise HTTPException(400, f"verdict must be one of {sorted(valid)}")
    con = scan_store.connect()
    try:
        # Table alias `db` here is SQL, unrelated to the Python `db` module
        # imported above — pre-existing name from when this joined two rows of
        # the same `detection` table (da/db, "detection A"/"detection B").
        sql = (
            "SELECT c.detection_id_a AS id_a, c.detection_id_b AS id_b, c.verdict,"
            " c.reasoning, c.model AS ai_model,"
            " ST_AsGeoJSON(da.geom) AS geom_a, da.lng AS lng_a, da.lat AS lat_a, da.area_m2 AS area_a,"
            " ST_AsGeoJSON(db.geom) AS geom_b, db.lng AS lng_b, db.lat AS lat_b, db.area_m2 AS area_b"
            " FROM ai_duplicate_check c"
            " JOIN detection da ON da.id = c.detection_id_a"
            " JOIN detection db ON db.id = c.detection_id_b"
            " WHERE da.review_status='confirmed' AND db.review_status='confirmed'"
        )
        args: list = []
        if verdict:
            sql += " AND c.verdict = %s"
            args.append(verdict)
        else:
            sql += " AND c.verdict != 'different_buildings'"
        sql += " ORDER BY CASE c.verdict WHEN 'same_building' THEN 0 ELSE 1 END, c.id"
        rows = con.execute(sql, args).fetchall()
    finally:
        con.close()
    pairs = [
        {
            "id_a": r["id_a"],
            "id_b": r["id_b"],
            "verdict": r["verdict"],
            "reasoning": r["reasoning"],
            "ai_model": r["ai_model"],
            "a": {
                "type": "Feature",
                "geometry": json.loads(r["geom_a"]),
                "properties": {"id": r["id_a"], "lng": r["lng_a"], "lat": r["lat_a"], "area_m2": r["area_a"]},
            },
            "b": {
                "type": "Feature",
                "geometry": json.loads(r["geom_b"]),
                "properties": {"id": r["id_b"], "lng": r["lng_b"], "lat": r["lat_b"], "area_m2": r["area_b"]},
            },
        }
        for r in rows
    ]
    return {"pairs": pairs, "count": len(pairs)}


@app.post("/api/ai-review/building-checks/{det_id}/dismiss", dependencies=PROTECTED)
def dismiss_building_check(det_id: int) -> dict:
    """Keep the footprint and record that a reviewer dismissed its flag."""
    con = scan_store.connect()
    try:
        row = con.execute(
            "SELECT reasoning FROM ai_building_check WHERE detection_id=%s", (det_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(404, f"no image check for detection {det_id}")
        with con.transaction():
            con.execute(
                "UPDATE ai_building_check SET verdict='building',"
                " reasoning='[human kept] ' || reasoning WHERE detection_id=%s",
                (det_id,),
            )
    finally:
        con.close()
    return {"detection_id": det_id, "verdict": "building"}


class DuplicateDismissIn(BaseModel):
    """Identify a duplicate flag by its two detection IDs.

    Why: Pairs are addressed by their two detection ids (order-insensitive), not
    the internal ai_duplicate_check row id, so the frontend doesn't need to know it.
    """

    id_a: int
    id_b: int


@app.post("/api/ai-review/duplicate-checks/dismiss", dependencies=PROTECTED)
def dismiss_duplicate_check(body: DuplicateDismissIn) -> dict:
    """Human disagrees with a same_building/uncertain pair flag — keep both.

    Why: Adjacent structures (house + shed) are common; when the reviewer says
    "these are two real buildings", the pair must leave the merge queue for good.
    """
    con = scan_store.connect()
    try:
        cur = con.execute(
            "SELECT id FROM ai_duplicate_check WHERE"
            " (detection_id_a=%s AND detection_id_b=%s) OR (detection_id_a=%s AND detection_id_b=%s)",
            (body.id_a, body.id_b, body.id_b, body.id_a),
        ).fetchone()
        if cur is None:
            raise HTTPException(404, f"no duplicate check for pair {body.id_a},{body.id_b}")
        with con.transaction():
            con.execute(
                "UPDATE ai_duplicate_check SET verdict='different_buildings',"
                " reasoning='[human kept] ' || reasoning WHERE id=%s",
                (cur["id"],),
            )
    finally:
        con.close()
    return {"id_a": body.id_a, "id_b": body.id_b, "verdict": "different_buildings"}


# --- Legacy Phase-3 candidates + Phase-4 household sampling frame -----------
# Candidates come from diff.py; households from enumerate_frame / frame rebuild.

@app.get("/api/candidates", dependencies=SENSITIVE_READ)
def candidates() -> dict:
    """Batch-pipeline candidate footprints with human review status (legacy path).

    Why: diff.py pre-computed building candidates before live scanning existed.
    This endpoint still serves them for comparison and older review workflows.

    Returns: GeoJSON FeatureCollection — geometry from edited_geometry if present,
    else original candidate geometry; status defaults to pending when no review row.

    Depends on: _con() → candidate + review tables (not scan_store detections).
    """
    con = _con()
    try:
        rows = con.execute(
            "SELECT c.id, ST_AsGeoJSON(c.geom) AS geometry, c.lng, c.lat, c.detector,"
            "       c.confidence, c.tile_id,"
            "       r.status, ST_AsGeoJSON(r.edited_geom) AS edited_geometry, r.note"
            " FROM candidate c LEFT JOIN review r ON r.candidate_id = c.id"
        ).fetchall()
    finally:
        con.close()
    features = []
    for r in rows:
        geom = json.loads(r["edited_geometry"]) if r["edited_geometry"] else json.loads(r["geometry"])
        features.append(
            {
                "type": "Feature",
                "geometry": geom,
                "properties": {
                    "id": r["id"],
                    "status": r["status"] or "pending",
                    "detector": r["detector"],
                    "confidence": r["confidence"],
                    "tile_id": r["tile_id"],
                    "note": r["note"],
                    "lng": r["lng"],
                    "lat": r["lat"],
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


@app.post("/api/review", dependencies=PROTECTED)
def review(body: ReviewIn) -> dict:
    """Save or update a human decision on one batch-pipeline candidate.

    Why: Persists confirm/reject/edit for diff.py candidates (separate from live-scan
    /api/detections/* endpoints). Uses UPSERT so repeated saves update the same row.

    Side effects: INSERT or UPDATE on the `review` table; commits to the database.

    Returns: {"ok": True, candidate_id, status}.

    Raises: HTTP 404 if candidate_id does not exist.
    """
    if body.status not in VALID_STATUS:
        raise HTTPException(400, f"status must be one of {sorted(VALID_STATUS)}")
    if body.edited_geometry is not None:
        api_security.check_geometry_size(body.edited_geometry)
    con = _con()
    try:
        if not con.execute("SELECT 1 FROM candidate WHERE id=%s", (body.candidate_id,)).fetchone():
            raise HTTPException(404, "unknown candidate_id")
        con.execute(
            f"INSERT INTO review(candidate_id, status, edited_geom, reviewer, note, updated_at)"
            f" VALUES (%s,%s,{db.GEOM_WRITE},%s,%s,now())"
            " ON CONFLICT(candidate_id) DO UPDATE SET"
            "   status=excluded.status, edited_geom=excluded.edited_geom,"
            "   reviewer=excluded.reviewer, note=excluded.note, updated_at=now()",
            (
                body.candidate_id,
                body.status,
                json.dumps(body.edited_geometry) if body.edited_geometry else None,
                body.reviewer,
                body.note,
            ),
        )
        con.commit()
    finally:
        con.close()
    return {"ok": True, "candidate_id": body.candidate_id, "status": body.status}


@app.get("/api/stats")
def stats() -> dict:
    """Count batch-pipeline review decisions by status (legacy path).

    Why: Dashboard/summary for diff.py candidate review progress (not live-scan stats —
    use /api/detection-stats for those).

    Returns: Dict mapping status → count, plus total.
    """
    con = _con()
    try:
        rows = con.execute("SELECT status, COUNT(*) n FROM review GROUP BY status").fetchall()
    finally:
        con.close()
    counts = {r["status"]: r["n"] for r in rows}
    counts["total"] = sum(counts.values())
    return counts


@app.get("/api/households", dependencies=SENSITIVE_READ)
def households() -> dict:
    """The enumerated, stratified frame (Phase 4) as GeoJSON."""
    import enumerate_frame

    area = areas.current_area()
    con = _con()
    try:
        rows = con.execute(
            "SELECT household_id, stratum_id, source, candidate_id, detection_id, frame_key,"
            f" {db.GEOM_READ}, lng, lat FROM household ORDER BY household_id"
        ).fetchall()
        reviewed = {
            r["cell_id"]
            for r in con.execute(
                "SELECT cell_id FROM grid_community_review WHERE status = 'reviewed'"
            ).fetchall()
        }
    finally:
        con.close()
    features = [
        {
            "type": "Feature",
            "geometry": json.loads(r["geometry"]),
            "properties": {
                "household_id": r["household_id"],
                # frame_key and detection_id are the durable links back to the
                # building. household_id is the sampling number and is only
                # stable because enumerate_frame carries it forward by frame_key.
                "frame_key": r["frame_key"],
                "detection_id": r["detection_id"],
                "stratum_id": r["stratum_id"],
                "source": r["source"],
                "candidate_id": r["candidate_id"],
                "lng": r["lng"],
                "lat": r["lat"],
                "house id": r["household_id"],
                "Strata": r["stratum_id"],
                "Latitude": f"{float(r['lat']):.6f}",
                "Longitude": f"{float(r['lng']):.6f}",
                "additional community review": enumerate_frame.additional_community_review(
                    r["lng"], r["lat"], reviewed,
                    aoi=area.bbox,
                    cell_m=area.grid_review_cell_m,
                    overlap=area.grid_review_overlap,
                ),
            },
        }
        for r in rows
    ]
    return {"type": "FeatureCollection", "features": features}


@app.get("/api/frame-stats")
def frame_stats() -> dict:
    """Household sampling frame counts by stratum (Phase 4 summary).

    Why: Researchers need to verify the stratified sample size per geographic stratum
    before field work. Also returns drift vs confirmed detections and last rebuild
    metadata from ``frame_build``.

    Returns: by_stratum, total, drift, last_build.
    """
    con = _con()
    try:
        return _frame_stats_payload(con)
    finally:
        con.close()


@app.get("/api/frame/drift", dependencies=SENSITIVE_READ)
def frame_drift(limit: int = 500) -> dict:
    """Rows from v_frame_drift — confirmed missing from frame or stale in frame.

    Why: Database page detail list after aggregates from /api/frame-stats.
    """
    if limit < 1 or limit > 2000:
        raise HTTPException(400, "limit must be between 1 and 2000")
    con = _con()
    try:
        rows = con.execute(
            "SELECT drift, detection_id, household_id, lng, lat"
            " FROM v_frame_drift ORDER BY drift, detection_id NULLS LAST"
            " LIMIT %s",
            (limit,),
        ).fetchall()
        items = [dict(r) for r in rows]
    finally:
        con.close()
    return {"items": items, "count": len(items)}


@app.get("/api/households.csv", dependencies=SENSITIVE_READ)
def households_csv() -> Response:
    """Download the household sampling frame as CSV (no geometry — points only).

    Why: Statisticians often want spreadsheet-friendly coordinates and ids without
    loading GeoJSON into GIS.

    Returns: text/csv with house id, Strata, Latitude, Longitude, additional
    community review, then frame_key and source. Latitude and Longitude are text.
    ``yes`` means the building centroid is inside a community-reviewed cell.
    ``frame_key`` is the durable identity — keep it if you join a later rebuild.
    """
    import enumerate_frame

    area = areas.current_area()
    con = _con()
    try:
        rows = con.execute(
            "SELECT household_id, frame_key, stratum_id, source, lng, lat"
            " FROM household ORDER BY household_id"
        ).fetchall()
        reviewed = {
            r["cell_id"]
            for r in con.execute(
                "SELECT cell_id FROM grid_community_review WHERE status = 'reviewed'"
            ).fetchall()
        }
    finally:
        con.close()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(enumerate_frame.CSV_HEADERS)
    for r in rows:
        writer.writerow([
            r["household_id"],
            r["stratum_id"],
            f"{float(r['lat']):.6f}",
            f"{float(r['lng']):.6f}",
            enumerate_frame.additional_community_review(
                r["lng"], r["lat"], reviewed,
                aoi=area.bbox,
                cell_m=area.grid_review_cell_m,
                overlap=area.grid_review_overlap,
            ),
            r["frame_key"],
            r["source"],
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=households.csv"},
    )


# --- Accuracy queue status (Hard FN / MS-miss paint progress) ----------------

def _status_path(name: str) -> Path:
    """Locate the saved offline QA queue-status file under the export directory."""
    return areas.current_area().export_dir / name


def _read_status(name: str) -> dict:
    """Read a saved QA status map, returning an empty map when the file is unavailable."""
    path = _status_path(name)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        return data.get("status", data) if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _write_status(name: str, status: dict) -> dict:
    """Merge client status keys into the on-disk map (never wipe unknown keys)."""
    areas.current_area().export_dir.mkdir(parents=True, exist_ok=True)
    current = _read_status(name)
    merged = {**current, **{str(k): str(v) for k, v in status.items()}}
    _status_path(name).write_text(json.dumps({"status": merged}, indent=1))
    return merged


class StatusBody(BaseModel):
    """Validate the saved marks for an offline QA location queue."""
    status: dict[str, str]


@app.get("/api/hard-fn-status")
def hard_fn_status_get() -> dict:
    """Persisted Hard-FN paint queue decisions (visited / no_structure)."""
    return {"status": _read_status("hard_fn_status.json")}


@app.post("/api/hard-fn-status", dependencies=PROTECTED)
def hard_fn_status_post(body: StatusBody) -> dict:
    """Save visited or no-structure marks for the hard-miss QA queue."""
    merged = _write_status("hard_fn_status.json", body.status)
    return {"ok": True, "count": len(merged), "status": merged}


@app.get("/api/ms-miss-status")
def ms_miss_status_get() -> dict:
    """Persisted MS-miss paint queue decisions."""
    return {"status": _read_status("ms_miss_status.json")}


@app.post("/api/ms-miss-status", dependencies=PROTECTED)
def ms_miss_status_post(body: StatusBody) -> dict:
    """Save progress marks for Microsoft footprints still missing a confirmed match."""
    merged = _write_status("ms_miss_status.json", body.status)
    return {"ok": True, "count": len(merged), "status": merged}


# --- Grid Review Mode (human section-complete over land cells) --------------

_grid_land_cache: dict[str, list[tuple[str, tuple[float, float, float, float]]]] = {}


def _grid_land_cells() -> list[tuple[str, tuple[float, float, float, float]]]:
    """Land review cells (cached): large non-overlapping squares intersecting land.

    Uses the current area's grid-review cell size / overlap (default 400 m, 0
    overlap) so sections do not stack. Boundary geometry filters ocean/outside
    the area (see areas.Area.boundary_path; harmlessly absent for an area with
    no boundary file yet, e.g. Ann Arbor — land_review_cells treats a missing
    boundary as "no filter" and uses the area's bbox instead). Batch 500 m
    progress ids are not applied (different cell size).
    """
    area = areas.current_area()
    cached = _grid_land_cache.get(area.slug)
    if cached is not None:
        return cached
    import grid_cells as gc  # noqa: PLC0415

    island = gc.load_island_geometry(area.boundary_path)
    cells = gc.land_review_cells(
        None,
        aoi=area.bbox,
        island_geom=island,
        cell_m=area.grid_review_cell_m,
        overlap=area.grid_review_overlap,
    )
    _grid_land_cache[area.slug] = cells
    return cells


def _parse_grid_scope(scope: str | None) -> str:
    """``all`` = every land square; ``scanned`` = batch-scanned cells (the 537)."""
    raw = (scope or "all").strip().lower()
    if raw in ("all", "land"):
        return "all"
    if raw in ("scanned", "batch"):
        return "scanned"
    raise HTTPException(400, "scope must be 'all' or 'scanned'")


def _bbox_from_geojson_feature(feat: dict) -> tuple[float, float, float, float] | None:
    """Extract usable geographic bounds from a saved feature for grid-scope calculations."""
    geom = feat.get("geometry") or {}
    coords = geom.get("coordinates") or []
    if geom.get("type") == "Polygon" and coords:
        ring = coords[0]
    elif geom.get("type") == "MultiPolygon" and coords:
        ring = coords[0][0]
    else:
        return None
    try:
        xs = [float(p[0]) for p in ring]
        ys = [float(p[1]) for p in ring]
    except (TypeError, ValueError, IndexError):
        return None
    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


# (mtime_ns, cell list) per area — the done-GeoJSON only changes after a batch run.
_batch_scanned_cache: dict[str, tuple[int, list[tuple[str, tuple[float, float, float, float]]]]] = {}


def _batch_scanned_cells() -> list[tuple[str, tuple[float, float, float, float]]]:
    """Cells the overnight batch scanner finished, from confirmed_cells_scan_done.geojson.

    Why: Grid Review for false-positive sweeps should walk those ~537 squares, not
    every empty land cell on the city. Missing file → empty list (caller falls
    back to cells that currently have confirmed buildings).
    """
    import grid_cells as gc  # noqa: PLC0415

    area = areas.current_area()
    path = area.frontend_data_dir / "confirmed_cells_scan_done.geojson"
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        return []
    cached = _batch_scanned_cache.get(area.slug)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]

    try:
        payload = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return []

    land_map = {cid: bbox for cid, bbox in _grid_land_cells()}
    cells: list[tuple[str, tuple[float, float, float, float]]] = []
    seen: set[str] = set()
    for feat in payload.get("features") or []:
        if not isinstance(feat, dict):
            continue
        props = feat.get("properties") or {}
        cid = str(props.get("id") or props.get("cell_id") or "").strip()
        if not cid or cid in seen:
            continue
        bbox = land_map.get(cid) or _bbox_from_geojson_feature(feat)
        if bbox is None:
            continue
        seen.add(cid)
        cells.append((cid, bbox))
    cells.sort(key=lambda x: gc.cell_sort_key(x[0]))
    _batch_scanned_cache[area.slug] = (mtime_ns, cells)
    return cells


_cells_with_confirmed_cache: dict[str, tuple[tuple, list, list]] = {}


def _cells_with_confirmed_buildings() -> list[tuple[str, tuple[float, float, float, float]]]:
    """Land cells that currently contain ≥1 confirmed building (scanned-scope fallback)."""
    import grid_cells as gc  # noqa: PLC0415

    land = _grid_land_cells()
    land_ids = {cid for cid, _ in land}
    bbox_by_id = {cid: bbox for cid, bbox in land}
    counts: dict[str, int] = {cid: 0 for cid in land_ids}
    area = areas.current_area()
    aoi = area.bbox
    cell_m = area.grid_review_cell_m
    overlap = area.grid_review_overlap
    con = scan_store.connect()
    try:
        signature = scan_store._confirmed_signature(con)
        cached = _cells_with_confirmed_cache.get(area.slug)
        if cached is not None and cached[0] == signature and cached[1] == land:
            return cached[2]
        rows = con.execute(
            "SELECT lng, lat FROM detection WHERE review_status='confirmed'"
        ).fetchall()
    finally:
        con.close()
    for r in rows:
        lng, lat = float(r["lng"]), float(r["lat"])
        cid = gc.cell_id_at(lng, lat, aoi=aoi, cell_m=cell_m, overlap=overlap)
        if cid is not None and cid in counts:
            counts[cid] += 1
    result = [
        (cid, bbox_by_id[cid])
        for cid, n in sorted(counts.items(), key=lambda x: gc.cell_sort_key(x[0]))
        if n >= 1
    ]
    _cells_with_confirmed_cache[area.slug] = (signature, land, result)
    return result


def _grid_cells_for_scope(scope: str) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Choose all land, batch-scanned cells, or building-bearing cells for the requested review scope."""
    parsed = _parse_grid_scope(scope)
    if parsed == "all":
        return _grid_land_cells()
    scanned = _batch_scanned_cells()
    if scanned:
        return scanned
    return _cells_with_confirmed_buildings()


# Public grid routes stay open without an API key so the map can color cells.
# Human names are an audit detail, not something every visitor of those routes
# should receive. Automated reviewer labels stay so a cell can still be drawn as not-yet-human.
_AI_REVIEWER_LABELS = frozenset({"codex", "agent"})


def _public_reviewer(name: str | None) -> str | None:
    """Expose only the supported actor labels needed for the grid display."""
    if name in _AI_REVIEWER_LABELS:
        return name
    return None


def _grid_status_map(con: db.psycopg.Connection) -> dict[str, dict]:
    """Read stored grid decisions once so all visible cells can be labeled consistently."""
    return {
        r["cell_id"]: r
        for r in con.execute(
            "SELECT cell_id, status, completed_at, reviewer FROM grid_review_section"
        ).fetchall()
    }


def _community_status_map(con: db.psycopg.Connection) -> dict[str, str]:
    """cell_id -> flagged|reviewed. Names stay in the table and off this map."""
    return {
        r["cell_id"]: r["status"]
        for r in con.execute(
            "SELECT cell_id, status FROM grid_community_review"
        ).fetchall()
    }


def _require_grid_cell(cell_id: str, scope: str) -> None:
    """404 unless the cell is in the same land set complete uses."""
    land_ids = {cid for cid, _ in _grid_cells_for_scope(scope)}
    if cell_id not in land_ids:
        raise HTTPException(404, f"unknown land cell_id {cell_id}")


def _grid_sorted_pending(
    land: list[tuple[str, tuple[float, float, float, float]]],
    status_map: dict[str, dict],
) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Pending sections in row/col order (not lexicographic cell_id strings)."""
    import grid_cells as gc  # noqa: PLC0415

    pending = []
    for cell_id, bbox in sorted(land, key=lambda x: gc.cell_sort_key(x[0])):
        row = status_map.get(cell_id)
        if row is None or row["status"] != "complete":
            pending.append((cell_id, bbox))
    return pending


def _grid_next_payload(
    land: list[tuple[str, tuple[float, float, float, float]]],
    status_map: dict[str, dict],
) -> dict:
    """Build the next-cell response, including completion and pending counts."""
    import grid_cells as gc  # noqa: PLC0415

    pending = _grid_sorted_pending(land, status_map)
    if not pending:
        return {"done": True, "next_id": None, "next_center": None, "next_bbox": None}
    cell_id, bbox = pending[0]
    lng, lat = gc.bbox_center(bbox)
    w, s, e, n = bbox
    return {
        "done": False,
        "next_id": cell_id,
        "next_center": {"lng": lng, "lat": lat},
        "next_bbox": {"west": w, "south": s, "east": e, "north": n},
    }


@app.get("/api/grid-review/sections")
def grid_review_sections(scope: str = "all") -> dict:
    """Land-grid GeoJSON with human review status (pending|complete).

    Why: Grid Review Mode overlays reviewable sections and colors by progress.
    ``scope=scanned`` limits to batch-scanned cells (the overnight 537) so a
    false-positive pass does not walk empty land. Missing rows are pending.
    """
    import grid_cells as gc  # noqa: PLC0415

    land = _grid_cells_for_scope(scope)
    con = scan_store.connect()
    try:
        status_map = _grid_status_map(con)
        community_map = _community_status_map(con)
    finally:
        con.close()

    features = []
    for cell_id, bbox in land:
        row = status_map.get(cell_id)
        status = row["status"] if row else "pending"
        completed_at = row["completed_at"] if row else None
        lng, lat = gc.bbox_center(bbox)
        w, s, e, n = bbox
        features.append(
            {
                "type": "Feature",
                "geometry": gc.bbox_to_polygon(bbox),
                "properties": {
                    "id": cell_id,
                    "status": status,
                    "completed_at": completed_at,
                    "reviewer": _public_reviewer(row["reviewer"]) if row else None,
                    "community_status": community_map.get(cell_id),
                    "lng": lng,
                    "lat": lat,
                    "west": w,
                    "south": s,
                    "east": e,
                    "north": n,
                },
            }
        )
    return {
        "type": "FeatureCollection",
        "features": features,
        "count": len(features),
    }


@app.get("/api/grid-review/statuses")
def grid_review_statuses() -> dict:
    """Every non-pending cell's status, plus any cell with a community mark.

    Why: the sections payload is large; when another reviewer finishes,
    reopens, or flags a cell, open browsers patch their grid from this.
    Cells absent from ``cells`` are pending and have no community mark.
    Community reviewer names are not included.
    """
    con = scan_store.connect()
    try:
        status_map = _grid_status_map(con)
        community_map = _community_status_map(con)
    finally:
        con.close()
    cells = {
        cell_id: {
            "status": row["status"],
            "completed_at": row["completed_at"],
            "reviewer": _public_reviewer(row["reviewer"]),
            "community_status": community_map.get(cell_id),
        }
        for cell_id, row in status_map.items()
    }
    for cell_id, community_status in community_map.items():
        if cell_id in cells:
            continue
        cells[cell_id] = {
            "status": "pending",
            "completed_at": None,
            "reviewer": None,
            "community_status": community_status,
        }
    return {"cells": cells}


# (confirmed_signature, min_count, payload) per area — signature must change when
# the confirmed *set* changes, not just the count (confirm A + reject B is stable
# on COUNT(*) alone). Same fingerprint as scan_store._confirmed_signature.
_grid_with_buildings_cache: dict[str, tuple[tuple, int, dict]] = {}


@app.get("/api/grid-review/with-buildings")
def grid_review_with_buildings(min_count: int = 1) -> dict:
    """Land-grid cells that contain at least ``min_count`` confirmed buildings.

    Why: Batch scanners and the map overlay target settled areas (cells that
    already have confirmed stock) instead of empty land. Centroids (lng/lat)
    decide membership. Cached until the confirmed detection *set* changes.
    """
    import grid_cells as gc  # noqa: PLC0415

    area = areas.current_area()
    if min_count < 1:
        raise HTTPException(400, "min_count must be >= 1")

    land = _grid_land_cells()
    con = scan_store.connect()
    try:
        signature = scan_store._confirmed_signature(con)
        cached = _grid_with_buildings_cache.get(area.slug)
        if cached is not None and cached[0] == signature and cached[1] == min_count:
            return cached[2]
        rows = con.execute(
            "SELECT id, lng, lat FROM detection WHERE review_status='confirmed'"
        ).fetchall()
    finally:
        con.close()

    land_ids = {cid for cid, _ in land}
    bbox_by_id = {cid: bbox for cid, bbox in land}
    counts: dict[str, int] = {cid: 0 for cid in land_ids}
    aoi = area.bbox
    cell_m = area.grid_review_cell_m
    overlap = area.grid_review_overlap
    max_east = max((bbox[2] for _, bbox in land), default=0.0)
    max_north = max((bbox[3] for _, bbox in land), default=0.0)

    for _det_id, lng, lat in (
        (int(r["id"]), float(r["lng"]), float(r["lat"])) for r in rows
    ):
        # O(1) path when land cells come from build_grid over area.bbox.
        cid = gc.cell_id_at(lng, lat, aoi=aoi, cell_m=cell_m, overlap=overlap)
        if cid is not None and cid in counts:
            counts[cid] += 1
            continue
        # Fallback for non-canonical land lists (unit tests) or rare edge clips.
        for cid2, (w, s, e, n) in land:
            east_ok = lng < e or (e == max_east and lng <= e)
            north_ok = lat < n or (n == max_north and lat <= n)
            if w <= lng and east_ok and s <= lat and north_ok:
                counts[cid2] += 1
                break

    features = []
    for cid, n in counts.items():
        if n < min_count:
            continue
        bbox = bbox_by_id[cid]
        w, s, e, n_box = bbox
        lng, lat = gc.bbox_center(bbox)
        features.append(
            {
                "type": "Feature",
                "geometry": gc.bbox_to_polygon(bbox),
                "properties": {
                    "id": cid,
                    "confirmed_count": n,
                    "lng": lng,
                    "lat": lat,
                    "west": w,
                    "south": s,
                    "east": e,
                    "north": n_box,
                },
            }
        )
    features.sort(key=lambda f: gc.cell_sort_key(str(f["properties"]["id"])))
    confirmed_n = signature[0]
    payload = {
        "type": "FeatureCollection",
        "features": features,
        "count": len(features),
        "min_count": min_count,
        "confirmed_total": confirmed_n,
        "cell_m": area.grid_review_cell_m,
    }
    _grid_with_buildings_cache[area.slug] = (signature, min_count, payload)
    return payload


@app.get("/api/grid-review/summary")
def grid_review_summary(scope: str = "all") -> dict:
    """Counts for Grid Review Mode progress HUD."""
    land = _grid_cells_for_scope(scope)
    con = scan_store.connect()
    try:
        status_map = _grid_status_map(con)
        community_map = _community_status_map(con)
    finally:
        con.close()
    complete = 0
    ai_reviewed = 0
    community_flagged = 0
    community_reviewed = 0
    for cell_id, _ in land:
        row = status_map.get(cell_id)
        if row and row["status"] == "complete":
            complete += 1
            if row["reviewer"] in {"codex", "agent"}:
                ai_reviewed += 1
        mark = community_map.get(cell_id)
        if mark == "flagged":
            community_flagged += 1
        elif mark == "reviewed":
            community_reviewed += 1
    total = len(land)
    pending = total - complete
    nxt = _grid_next_payload(land, status_map)
    return {
        "total": total,
        "complete": complete,
        "ai_reviewed": ai_reviewed,
        "pending": pending,
        "community_flagged": community_flagged,
        "community_reviewed": community_reviewed,
        "active_id": nxt.get("next_id"),
        "done": bool(nxt.get("done")),
    }


@app.get("/api/grid-review/next")
def grid_review_next(scope: str = "all") -> dict:
    """First unreviewed land section (stable cell_id order), or done=true."""
    land = _grid_cells_for_scope(scope)
    con = scan_store.connect()
    try:
        status_map = _grid_status_map(con)
    finally:
        con.close()
    return _grid_next_payload(land, status_map)


@app.post("/api/grid-review/sections/{cell_id}/complete", dependencies=PROTECTED)
def grid_review_complete(
    cell_id: str, scope: str = "all", actor: str = Depends(_actor_from_header)
) -> dict:
    """Mark one grid section complete and return the next unreviewed cell.

    Why: Box-by-box accuracy review — save progress and report the next
    unreviewed cell (the UI stays put; the agent and summary use next_id).
    Does not reset or delete other rows when Grid Mode is toggled off in the UI.
    ``scope`` keeps Next inside the same set (all land vs batch-scanned cells).
    Header: X-Reviewer — stored as grid_review_section.reviewer.
    """
    land = _grid_cells_for_scope(scope)
    land_ids = {cid for cid, _ in land}
    if cell_id not in land_ids:
        raise HTTPException(404, f"unknown land cell_id {cell_id}")

    con = scan_store.connect()
    try:
        con.execute(
            "INSERT INTO grid_review_section(cell_id, status, completed_at, reviewer, updated_at)"
            " VALUES (%s, 'complete', now(), %s, now())"
            " ON CONFLICT(cell_id) DO UPDATE SET"
            " status='complete',"
            " completed_at=now(),"
            " reviewer=EXCLUDED.reviewer,"
            " updated_at=now()",
            (cell_id, actor),
        )
        con.commit()
        status_map = _grid_status_map(con)
        row = status_map.get(cell_id)
        completed_at = row["completed_at"] if row else None
        nxt = _grid_next_payload(land, status_map)
    finally:
        con.close()

    return {
        "cell_id": cell_id,
        "status": "complete",
        "reviewer": actor,
        "completed_at": completed_at,
        "next_id": nxt.get("next_id"),
        "next_center": nxt.get("next_center"),
        "next_bbox": nxt.get("next_bbox"),
        "done": bool(nxt.get("done")),
    }


@app.post("/api/grid-review/sections/{cell_id}/ai-reviewed", dependencies=PROTECTED)
def grid_review_ai_reviewed(cell_id: str, scope: str = "all") -> dict:
    """Record an automated check. The cell stays purple until a reviewer approves it."""
    return grid_review_complete(cell_id, scope=scope, actor="codex")


@app.post("/api/grid-review/sections/{cell_id}/pending", dependencies=PROTECTED)
def grid_review_reopen(cell_id: str, scope: str = "all") -> dict:
    """Undo section-complete — restore pending so the cell can be reviewed again.

    Why: Accidental Mark Complete / need to revisit a finished square. Deletes the
    row (missing row = pending). Keeps focus on the reopened cell.
    """
    land = _grid_cells_for_scope(scope)
    land_ids = {cid for cid, _ in land}
    if cell_id not in land_ids:
        raise HTTPException(404, f"unknown land cell_id {cell_id}")

    con = scan_store.connect()
    try:
        con.execute("DELETE FROM grid_review_section WHERE cell_id = %s", (cell_id,))
        con.commit()
        status_map = _grid_status_map(con)
        nxt = _grid_next_payload(land, status_map)
    finally:
        con.close()

    return {
        "cell_id": cell_id,
        "status": "pending",
        "completed_at": None,
        "next_id": nxt.get("next_id"),
        "next_center": nxt.get("next_center"),
        "next_bbox": nxt.get("next_bbox"),
        "done": bool(nxt.get("done")),
    }


@app.post("/api/grid-review/sections/{cell_id}/community-flag", dependencies=PROTECTED)
def grid_community_flag(
    cell_id: str, scope: str = "all", actor: str = Depends(_actor_from_header)
) -> dict:
    """Flag a cell for community review, including sending a reviewed cell back.

    Re-flagging clears the previous community review so the cell is waiting again.
    The reviewer name is stored and is not part of this response.
    """
    _require_grid_cell(cell_id, scope)
    con = scan_store.connect()
    try:
        con.execute(
            "INSERT INTO grid_community_review"
            "(cell_id, status, flagged_at, flagged_by, reviewed_at, reviewed_by, updated_at)"
            " VALUES (%s, 'flagged', now(), %s, NULL, NULL, now())"
            " ON CONFLICT(cell_id) DO UPDATE SET"
            " status='flagged',"
            " flagged_at=now(),"
            " flagged_by=EXCLUDED.flagged_by,"
            " reviewed_at=NULL,"
            " reviewed_by=NULL,"
            " updated_at=now()",
            (cell_id, actor),
        )
        con.commit()
    finally:
        con.close()
    return {"cell_id": cell_id, "community_status": "flagged"}


@app.post("/api/grid-review/sections/{cell_id}/community-reviewed", dependencies=PROTECTED)
def grid_community_reviewed(
    cell_id: str, scope: str = "all", actor: str = Depends(_actor_from_header)
) -> dict:
    """Record that a community member reviewed this cell.

    A prior flag is not required. An existing flag's who/when is kept.
    """
    _require_grid_cell(cell_id, scope)
    con = scan_store.connect()
    try:
        con.execute(
            "INSERT INTO grid_community_review"
            "(cell_id, status, flagged_at, flagged_by, reviewed_at, reviewed_by, updated_at)"
            " VALUES (%s, 'reviewed', NULL, NULL, now(), %s, now())"
            " ON CONFLICT(cell_id) DO UPDATE SET"
            " status='reviewed',"
            " reviewed_at=now(),"
            " reviewed_by=EXCLUDED.reviewed_by,"
            " updated_at=now()",
            (cell_id, actor),
        )
        con.commit()
    finally:
        con.close()
    return {"cell_id": cell_id, "community_status": "reviewed"}


@app.post("/api/grid-review/sections/{cell_id}/community-clear", dependencies=PROTECTED)
def grid_community_clear(cell_id: str, scope: str = "all") -> dict:
    """Remove the community flag or reviewed mark. Completion status is untouched."""
    _require_grid_cell(cell_id, scope)
    con = scan_store.connect()
    try:
        con.execute("DELETE FROM grid_community_review WHERE cell_id = %s", (cell_id,))
        con.commit()
    finally:
        con.close()
    return {"cell_id": cell_id, "community_status": None}


class PaintLaterIn(BaseModel):
    """Map coordinates for a footprint a reviewer wants to draw later."""
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False)


class PaintLaterResultIn(BaseModel):
    """Outcome of processing a saved point, with either a detection ID or an error."""
    detection_id: int | None = None
    error: str | None = None


def _paint_later_public(row) -> dict:
    """Fields the browser is allowed to see. Reviewer names are not stored here."""
    return {
        "id": row["id"],
        "lat": row["lat"],
        "lng": row["lng"],
        "cell_id": row["cell_id"],
        "status": row["status"],
        "error": row["error"],
        "detection_id": row["detection_id"],
    }


@app.get("/api/paint-later", dependencies=SENSITIVE_READ)
def paint_later_list(include_done: bool = False) -> dict:
    """Every saved Paint-later pin, oldest first.

    Reading the list does not start SAM. ``queued`` still needs a run, ``failed``
    can be retried, and ``done`` already has a pending detection_id.
    """
    con = _con()
    try:
        rows = con.execute(
            "SELECT id, lat, lng, cell_id, status, error, detection_id"
            " FROM paint_later_point"
            + ("" if include_done else " WHERE status <> 'done'") + " ORDER BY id"
        ).fetchall()
    finally:
        con.close()
    return {"points": [_paint_later_public(r) for r in rows]}


@app.post("/api/paint-later", dependencies=PROTECTED)
def paint_later_add(body: PaintLaterIn) -> dict:
    """Remember one missing roof.

    Stores latitude, longitude, and the grid cell that contains the click.
    Does not call the segmentation model and does not write grid_review_section
    or grid_community_review, so the square can already be green, yellow, or
    light blue when the pin is saved.
    """
    import grid_cells as gc

    area = areas.current_area()
    cell_id = gc.cell_id_at(
        body.lng, body.lat,
        aoi=area.bbox, cell_m=area.grid_review_cell_m, overlap=area.grid_review_overlap,
    )
    con = scan_store.connect()
    try:
        row = con.execute(
            "INSERT INTO paint_later_point(lat, lng, cell_id) VALUES (%s,%s,%s)"
            " RETURNING id, lat, lng, cell_id, status, error, detection_id",
            (body.lat, body.lng, cell_id),
        ).fetchone()
        con.commit()
    finally:
        con.close()
    return _paint_later_public(row)


@app.post("/api/paint-later/{point_id}/save", dependencies=PROTECTED)
def paint_later_save(
    point_id: int, body: ManualDetectionIn, actor: str = Depends(_actor_from_header),
) -> dict:
    """Save a pending roof and close its pin atomically; retries return the same roof."""
    api_security.check_geometry_size(body.geometry)
    con = scan_store.connect()
    try:
        with con.transaction():
            point = con.execute(
                "SELECT detection_id FROM paint_later_point WHERE id = %s FOR UPDATE",
                (point_id,),
            ).fetchone()
            if point is None:
                raise HTTPException(404, f"unknown paint-later point {point_id}")
            if point["detection_id"] is not None:
                row = con.execute(
                    f"SELECT *, {db.GEOM_READ} FROM detection WHERE id = %s",
                    (point["detection_id"],),
                ).fetchone()
                return scan_store.detection_feature(row)
            feature = scan_store.insert_manual_detection(
                con, body.geometry, model="paint", status="pending", actor=actor,
            )
            con.execute(
                "UPDATE paint_later_point SET status = 'done', error = NULL,"
                " detection_id = %s, updated_at = now() WHERE id = %s",
                (feature["properties"]["id"], point_id),
            )
        return feature
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        con.close()


@app.delete("/api/paint-later/{point_id}", dependencies=PROTECTED)
def paint_later_delete(point_id: int) -> dict:
    """Remove a pin the reviewer decided not to paint. Cell status is unchanged."""
    con = scan_store.connect()
    try:
        deleted = con.execute(
            "DELETE FROM paint_later_point WHERE id = %s RETURNING id", (point_id,)
        ).fetchone()
        con.commit()
    finally:
        con.close()
    if deleted is None:
        raise HTTPException(404, f"unknown paint-later point {point_id}")
    return {"id": point_id, "deleted": True}


@app.post("/api/paint-later/{point_id}/result", dependencies=PROTECTED)
def paint_later_result(point_id: int, body: PaintLaterResultIn) -> dict:
    """Record that a queued pin was segmented, or why it failed.

    The browser runs ``/api/jobs/paint`` and then saves the polygon itself.
    This route only updates the pin. A detection_id marks it done; an error
    leaves it failed so Run queued paints can try again. Grid colors are not
    written here.
    """
    if (body.detection_id is not None) == bool(body.error):
        raise HTTPException(400, "Provide exactly one of detection_id or error")
    status = "done" if body.detection_id is not None and not body.error else "failed"
    con = scan_store.connect()
    try:
        row = con.execute(
            "UPDATE paint_later_point"
            " SET status = %s, error = %s, detection_id = %s, updated_at = now()"
            " WHERE id = %s AND status <> 'done'"
            " RETURNING id, lat, lng, cell_id, status, error, detection_id",
            (status, body.error, body.detection_id, point_id),
        ).fetchone()
        con.commit()
    finally:
        con.close()
    if row is None:
        raise HTTPException(409, "Pin is already done or no longer exists; refresh the queue")
    return _paint_later_public(row)


@app.post("/api/frame/rebuild", dependencies=PROTECTED)
def frame_rebuild() -> dict:
    """Re-run enumerate_frame so household exports match live confirmed detections.

    Why: After large confirm/reject waves the sampling frame drifts until rebuild.
    Returns: frame-stats style summary after rebuild (including drift + last_build).
    """
    import enumerate_frame

    try:
        enumerate_frame.main()
    except Exception as e:
        raise HTTPException(
            500,
            api_security.upstream_detail("frame rebuild failed.", str(e)),
        ) from e
    con = _con()
    try:
        payload = _frame_stats_payload(con)
    finally:
        con.close()
    return {"ok": True, **payload}


from agent.router import router as agent_router

app.include_router(agent_router)


@app.get("/api/city-grid")
def get_city_grid(scanned_only: bool = False) -> dict:
    """Return grid geometries and progress from one database snapshot."""
    clause = " AND scan_count > 0" if scanned_only else ""
    with db.connect() as con, con.transaction():
        con.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        rows = con.execute(
            "SELECT cell_id, state, scan_count, ST_AsGeoJSON(geom) AS geometry "
            "FROM scan_grid_cell WHERE size_m = %s" + clause + " ORDER BY cell_id",
            (config.GRID_CELL_M,),
        ).fetchall()
        return {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "geometry": json.loads(row["geometry"]),
                 "properties": {"id": row["cell_id"], "status": row["state"], "scan_count": row["scan_count"]}}
                for row in rows
            ],
            "progress": city_scan.progress(con),
        }


@app.get("/api/city-grid/progress")
def get_city_progress() -> dict:
    """Return scan totals without sending the cell geometries."""
    with db.connect() as con:
        return city_scan.progress(con)


@app.get("/api/baseline")
def get_baseline() -> dict:
    """Return the optional reference footprint layer with its source labels."""
    with db.connect() as con:
        rows = con.execute(
            "SELECT footprint_id, source, ST_AsGeoJSON(geom) AS geometry FROM baseline_footprint ORDER BY footprint_id"
        ).fetchall()
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": json.loads(row["geometry"]),
         "properties": {"id": row["footprint_id"], "source": row["source"]}} for row in rows
    ]}


@app.get("/api/reference")
def get_reference() -> dict:
    """Return the local review strata, or an empty layer when none are configured."""
    if not config.REFERENCE_STRATA_PATH.is_file():
        return {"type": "FeatureCollection", "features": []}
    return json.loads(config.REFERENCE_STRATA_PATH.read_text())


def _baseline_differences(con, *, missing_from_baseline: bool, limit: int | None = None):
    if missing_from_baseline:
        outer, inner = "detection d", "baseline_footprint b"
        main, other = "d", "b"
        identifier = "d.id"
        restrictions = "d.review_status='confirmed' AND EXISTS (SELECT 1 FROM baseline_footprint)"
    else:
        outer, inner = "baseline_footprint b", "detection d"
        main, other = "b", "d"
        identifier = "b.footprint_id"
        restrictions = "true"
    inner_restriction = " AND d.review_status IN ('pending','confirmed')" if not missing_from_baseline else ""
    return con.execute(
        f"""SELECT {identifier} AS id, ST_AsGeoJSON({main}.geom) AS geometry
            FROM {outer} WHERE {restrictions} AND NOT EXISTS (
              SELECT 1 FROM {inner} WHERE ST_Intersects({main}.geom, {other}.geom){inner_restriction}
                AND (ST_Covers({other}.geom, ST_Centroid({main}.geom))
                 OR ST_Area(ST_Transform(ST_Intersection({main}.geom,{other}.geom),%s))
                    >= %s * ST_Area(ST_Transform({main}.geom,%s))))
            ORDER BY {identifier} LIMIT %s""",
        (config.METRIC_SRID, config.COVER_THRESHOLD, config.METRIC_SRID, limit),
    ).fetchall()


@app.get("/api/qa/candidate-missing")
def candidate_missing() -> dict:
    """Return confirmed outlines without a matching reference footprint."""
    with db.connect() as con:
        rows = _baseline_differences(con, missing_from_baseline=True)
    return _difference_features(rows)


@app.get("/api/qa/baseline-gaps")
def baseline_gaps() -> dict:
    """Return reference outlines without a matching active detection."""
    with db.connect() as con:
        rows = _baseline_differences(con, missing_from_baseline=False)
    return _difference_features(rows)


def _difference_features(rows) -> dict:
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": json.loads(row["geometry"]), "properties": {"id": row["id"]}}
        for row in rows
    ]}


class ViewportCellIn(BaseModel):
    """Map extent in west, south, east and north order."""
    bbox: tuple[float, float, float, float]


@app.post("/api/city-grid/scan-next", dependencies=EXPENSIVE)
def scan_view_cell(body: ViewportCellIn) -> dict:
    """Claim and scan one available cell intersecting the current viewport."""
    west, south, east, north = body.bbox
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise HTTPException(422, "Invalid viewport.")
    if api_security.bbox_area_km2(body.bbox) > 1.5:
        raise HTTPException(422, "Zoom in to scan visible cells.")
    if not models.model_version("sam3"):
        raise HTTPException(503, "Set SAM3_MODEL_VERSION and start the model service to scan.")
    cell = city_scan.claim(bbox=body.bbox)
    if cell is None:
        return {"cell_id": None}
    return city_scan.finish(cell)


@app.post("/api/jobs/scan-grid", dependencies=EXPENSIVE)
def submit_scan_grid_job() -> dict:
    """Queue a loop that scans every remaining city grid cell."""
    for job in job_queue.list_jobs(limit=50):
        if job.kind == "scan-grid" and job.status in ("queued", "running"):
            raise HTTPException(409, "A grid scan is already running.")
    if not models.model_version("sam3"):
        raise HTTPException(503, "Set SAM3_MODEL_VERSION and start the model service to scan.")

    slot: dict[str, str | None] = {"id": None}

    def run() -> dict:
        def on_cell(info: dict) -> None:
            job_id = slot["id"]
            if job_id is None:
                for existing in job_queue.list_jobs(20):
                    if existing.kind == "scan-grid" and existing.status in ("queued", "running"):
                        job_id = slot["id"] = existing.id
                        break
            if job_id is not None:
                job_queue.set_progress(job_id, info)

        return city_scan.scan_remaining(on_cell=on_cell)

    ticket = _submit_job("scan-grid", run)
    slot["id"] = ticket["job_id"]
    return ticket


class SplitFootprintIn(BaseModel):
    """A two-point cut in map coordinates and an optional edit revision."""
    line: tuple[tuple[float, float], tuple[float, float]]
    expected_revision: str | None = None


@app.post("/api/detections/{det_id}/split", dependencies=PROTECTED)
def split_footprint(det_id: int, body: SplitFootprintIn, actor: str = Depends(_actor_from_header)) -> dict:
    """Split one active footprint in metric coordinates and record the edit."""
    from shapely.geometry import LineString
    from shapely.ops import split, transform

    if any(not (-180 <= lng <= 180 and -90 <= lat <= 90) for lng, lat in body.line):
        raise HTTPException(422, "Invalid cut coordinates.")
    line = transform(city_geometry.TO_METRIC, LineString(body.line))
    if not 1 <= line.length <= 1500:
        raise HTTPException(422, "Draw a line between 1 m and 1,500 m long.")
    with db.connect() as con, con.transaction():
        row = con.execute(
            f"SELECT id, {db.GEOM_READ}, review_status, model, model_version, confidence, scan_id"
            " FROM detection WHERE id=%s FOR UPDATE", (det_id,),
        ).fetchone()
        if row is None or row["review_status"] not in ("pending", "confirmed"):
            raise HTTPException(404, "No active footprint with that ID.")
        if body.expected_revision is not None:
            attribute_table.guard(con, [det_id], {str(det_id): body.expected_revision})
        original = shape(json.loads(row["geometry"]))
        metric = transform(city_geometry.TO_METRIC, original)
        parts = sorted(city_geometry.polygons(split(metric, line)), key=lambda part: part.area, reverse=True)
        if len(parts) <= len(city_geometry.polygons(metric)) or min(p.area for p in parts) < 2:
            raise HTTPException(422, "The cut must cross the building and leave pieces of at least 2 m².")
        primary, *rest = [transform(city_geometry.TO_WGS, p) for p in parts]
        area, compactness = scan_store.metrics(primary)
        con.execute(
            f"UPDATE detection SET geom={db.GEOM_WRITE}, lng=%s, lat=%s, area_m2=%s, compactness=%s WHERE id=%s",
            (json.dumps(mapping(primary)), primary.centroid.x, primary.centroid.y, area, compactness, det_id),
        )
        ids = []
        for part in rest:
            feature = scan_store.insert_manual_detection(
                con, geometry=mapping(part), status=row["review_status"],
                model=row["model"], confidence=row["confidence"], actor=actor,
            )
            child = feature["properties"]["id"]
            con.execute(
                "UPDATE detection SET model_version=%s, scan_id=%s WHERE id=%s",
                (row["model_version"], row["scan_id"], child),
            )
            ids.append(child)
        scan_store.record_event(
            con, det_id, "split", from_status=row["review_status"], to_status=row["review_status"],
            actor=actor, payload={"prior_geometry": mapping(original), "children": ids},
        )
    return {"ids": [det_id, *ids]}


@app.get("/api/qa/duplicate-pairs")
def duplicate_pairs(bbox: str = Query(max_length=130), limit: int = Query(20, ge=1, le=100)) -> list:
    """Rank overlapping active outlines by metric intersection over union."""
    try:
        west, south, east, north = (float(value) for value in bbox.split(","))
    except ValueError as exc:
        raise HTTPException(422, "Expected four comma-separated viewport coordinates.") from exc
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise HTTPException(422, "Invalid viewport.")
    with db.connect() as con:
        rows = con.execute(
            """WITH candidates AS (
                SELECT a.id AS left_id, b.id AS right_id, a.lat, a.lng,
                       ST_Area(ST_Transform(ST_Intersection(a.geom,b.geom),%s)) AS shared,
                       ST_Area(ST_Transform(a.geom,%s)) + ST_Area(ST_Transform(b.geom,%s)) AS combined
                FROM detection a
                JOIN detection b ON b.id > a.id AND b.review_status = a.review_status
                  AND ST_Intersects(a.geom,b.geom)
                WHERE a.review_status IN ('pending','confirmed')
                  AND ST_Intersects(a.geom,ST_MakeEnvelope(%s,%s,%s,%s,4326))
            )
            SELECT left_id, right_id, lat, lng, shared / (combined-shared) AS iou
            FROM candidates WHERE combined > shared AND shared / NULLIF(combined-shared,0) >= %s
            ORDER BY iou DESC, left_id, right_id LIMIT %s""",
            (config.METRIC_SRID, config.METRIC_SRID, config.METRIC_SRID,
             west, south, east, north, config.DEDUP_IOU, limit),
        ).fetchall()
    return list(rows)


@app.post("/api/entrances/detect", dependencies=[Depends(api_security.require_api_key_strict),
    Depends(api_security.rate_limit_scan), Depends(api_security.limit_request_body)])
async def detect_entrances(request: Request) -> dict:
    """Send a validated street-level image to the worker for entrance detection."""
    from starlette.concurrency import run_in_threadpool

    media_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if media_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(415, "Choose a JPEG, PNG, or WebP image.")
    image = await request.body()
    if not image:
        raise HTTPException(422, "An image is required.")
    try:
        return await run_in_threadpool(models.entrance_model().detect_entrances, image)
    except requests.RequestException as exc:
        raise HTTPException(502, "Start the SAM 3 model service and check its local weights.") from exc
