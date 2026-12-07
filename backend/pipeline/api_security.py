"""Guard review endpoints with API keys, request limits and input bounds.

Configuration (environment, read once at import):
  REVIEW_API_KEY         Shared secret. Unset (default) = key checks disabled.
  REVIEW_API_HOST        Bind address; defaults to 127.0.0.1.
  DISABLE_OPENAPI        "1" to hide /docs, /redoc and the OpenAPI schema.
  SCAN_RATE_PER_MIN      Scans allowed per client per minute (default 12).
  MUTATION_RATE_PER_MIN  Mutations per client per minute (default 60).
  MAX_SCAN_AREA_KM2      Largest bbox a single scan may cover (default 25).
  MAX_GEOMETRY_VERTICES  Largest hand-drawn/imported polygon (default 10000).
  MAX_IMPORT_FEATURES    Largest import payload (default 100000).
  MAX_ERASE_RADIUS_M     Largest erase-circle radius in metres (default 500).
  MAX_BATCH_IDS          Largest confirm-batch / merge id list (default 500).
  MAX_REQUEST_BODY_BYTES Largest request body (default 10 MiB).
  CORS_ORIGINS           Comma-separated allowed browser origins.
"""
from __future__ import annotations

import hmac
import math
import os
import re
import time
from collections import defaultdict, deque

from fastapi import Header, HTTPException, Request
from starlette.responses import JSONResponse


def _env_int(name: str, default: int) -> int:
    """Read a whole-number setting, using the default when the environment value is invalid."""
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    """Read a numeric setting, using the default when the environment value is invalid."""
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


API_KEY = os.environ.get("REVIEW_API_KEY", "").strip()
REVIEW_API_HOST = os.environ.get("REVIEW_API_HOST", "127.0.0.1").strip()
DISABLE_OPENAPI = os.environ.get("DISABLE_OPENAPI", "").strip() in ("1", "true", "yes")
SCAN_RATE_PER_MIN = _env_int("SCAN_RATE_PER_MIN", 12)
MUTATION_RATE_PER_MIN = _env_int("MUTATION_RATE_PER_MIN", 60)
MAX_SCAN_AREA_KM2 = _env_float("MAX_SCAN_AREA_KM2", 25.0)
MAX_GEOMETRY_VERTICES = _env_int("MAX_GEOMETRY_VERTICES", 10_000)
MAX_IMPORT_FEATURES = _env_int("MAX_IMPORT_FEATURES", 100_000)
MAX_ERASE_RADIUS_M = _env_float("MAX_ERASE_RADIUS_M", 500.0)
MAX_BATCH_IDS = _env_int("MAX_BATCH_IDS", 500)
MAX_REQUEST_BODY_BYTES = _env_int("MAX_REQUEST_BODY_BYTES", 10 * 1024 * 1024)

_DEFAULT_CORS = (
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://localhost:5181,http://127.0.0.1:5181"
)
CORS_ORIGINS = [
    o.strip()
    for o in os.environ.get("CORS_ORIGINS", _DEFAULT_CORS).split(",")
    if o.strip()
]

_DEFAULT_ALLOWED_HOSTS = "localhost,127.0.0.1,*.localhost"
ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("ALLOWED_HOSTS", _DEFAULT_ALLOWED_HOSTS).split(",")
    if h.strip()
]

# Header name. Kept out of query strings on purpose: those end up in browser
# history, proxy logs, and shell history, which is exactly where a shared secret
# should not be.
API_KEY_HEADER = "X-API-Key"

_SCHEMA_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def api_key_required() -> bool:
    """True when a key is configured and therefore enforced."""
    return bool(API_KEY)


def _validate_key(x_api_key: str) -> None:
    """Check the supplied API key before allowing a protected operation."""
    if not API_KEY:
        return
    if not hmac.compare_digest(x_api_key.encode(), API_KEY.encode()):
        raise HTTPException(
            401,
            f"missing or invalid {API_KEY_HEADER} header",
            headers={"WWW-Authenticate": API_KEY_HEADER},
        )


def require_api_key(x_api_key: str = Header(default="", alias=API_KEY_HEADER)) -> None:
    """FastAPI dependency guarding mutating and expensive endpoints.

    With ``REVIEW_API_KEY`` unset the check is a no-op so a fresh local checkout
    still works; setting the variable locks it down with no code change.
    """
    _validate_key(x_api_key)


def require_api_key_if_configured(
    x_api_key: str = Header(default="", alias=API_KEY_HEADER),
) -> None:
    """Guard sensitive exports; never fail open on a non-local bind."""
    require_api_key_strict(x_api_key)


def require_api_key_strict(
    x_api_key: str = Header(default="", alias=API_KEY_HEADER),
) -> None:
    """Always require a key when the API is bound beyond localhost."""
    host = REVIEW_API_HOST.lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        if not API_KEY:
            raise HTTPException(
                503,
                "REVIEW_API_KEY must be set when binding to a non-localhost address",
            )
        _validate_key(x_api_key)
        return
    _validate_key(x_api_key)


def sanitize_schema_name(schema: str | None) -> str | None:
    """Reject schema names that could break out of a search_path setting."""
    if schema is None:
        return None
    if not _SCHEMA_RE.match(schema):
        raise ValueError(f"invalid schema name: {schema!r}")
    return schema


# --- Rate limiting -----------------------------------------------------------

# Per-client sliding windows. In-process and therefore per-worker, which is the
# right shape for a single-process research tool; a multi-worker deployment
# would need this in Redis.
_scan_hits: dict[str, deque[float]] = defaultdict(deque)
_mutation_hits: dict[str, deque[float]] = defaultdict(deque)


def _client_key(request: Request) -> str:
    """Identify the requesting client for per-client rate limits."""
    return request.client.host if request.client else "unknown"


def _rate_limit(request: Request, window: dict[str, deque[float]], limit: int, label: str) -> None:
    """Refuse excess requests and explain how long the client must wait before retrying."""
    if limit <= 0:
        return
    now = time.monotonic()
    hits = window[_client_key(request)]
    while hits and now - hits[0] > 60.0:
        hits.popleft()
    if len(hits) >= limit:
        retry_after = max(1, math.ceil(60.0 - (now - hits[0])))
        raise HTTPException(
            429,
            f"{label} rate limit reached ({limit}/min) — retry in {retry_after}s",
            headers={"Retry-After": str(retry_after)},
        )
    hits.append(now)


def rate_limit_scan(request: Request) -> None:
    """Cap how often one client can start a scan or paint."""
    _rate_limit(request, _scan_hits, SCAN_RATE_PER_MIN, "scan")


def rate_limit_mutation(request: Request) -> None:
    """Cap how often one client can mutate stored data."""
    _rate_limit(request, _mutation_hits, MUTATION_RATE_PER_MIN, "mutation")


def reset_rate_limits() -> None:
    """Clear all rate-limit windows (tests)."""
    _scan_hits.clear()
    _mutation_hits.clear()


# --- Request body cap --------------------------------------------------------


class RequestSafetyMiddleware:
    """Block cross-site writes and cap actual bytes before JSON parsing.

    CORS only controls whether a browser may read a response. A hostile website
    can still send a simple POST to a local, keyless API. Also, Content-Length
    alone doesn't limit chunked bodies. Check both at the ASGI boundary.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        origin = headers.get(b"origin")
        if origin is not None and origin.decode("latin-1") not in CORS_ORIGINS:
            return await JSONResponse({"detail": "Untrusted browser origin"}, status_code=403)(
                scope, receive, send
            )
        if MAX_REQUEST_BODY_BYTES <= 0:
            return await self.app(scope, receive, send)
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > MAX_REQUEST_BODY_BYTES:
                return await JSONResponse({"detail": "Request body exceeds byte limit"}, status_code=413)(
                    scope, receive, send
                )
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


async def limit_request_body(request: Request) -> None:
    """Reject oversized request bodies before handlers read them."""
    if MAX_REQUEST_BODY_BYTES <= 0:
        return
    length = request.headers.get("content-length")
    if length is None:
        return
    try:
        size = int(length)
    except ValueError:
        return
    if size > MAX_REQUEST_BODY_BYTES:
        raise HTTPException(
            413,
            f"request body exceeds {MAX_REQUEST_BODY_BYTES:,} byte limit",
        )


# --- Input caps ---------------------------------------------------------------


def bbox_area_km2(bbox: tuple[float, float, float, float]) -> float:
    """Approximate ground area of a WGS84 bbox in square kilometres."""
    west, south, east, north = bbox
    midlat = math.radians((south + north) / 2.0)
    km_per_deg_lat = 110.574
    km_per_deg_lng = 111.320 * math.cos(midlat)
    return abs(east - west) * km_per_deg_lng * abs(north - south) * km_per_deg_lat


def check_scan_bbox(bbox: tuple[float, float, float, float]) -> None:
    """Reject scan extents too large to serve."""
    if MAX_SCAN_AREA_KM2 <= 0:
        return
    area = bbox_area_km2(bbox)
    if area > MAX_SCAN_AREA_KM2:
        raise HTTPException(
            413,
            f"scan area {area:.1f} km² exceeds the {MAX_SCAN_AREA_KM2:.0f} km² limit —"
            " split it into smaller squares",
        )


def count_vertices(geometry: dict) -> int:
    """Count coordinate pairs in a GeoJSON geometry dict, however deeply nested."""

    def walk(node) -> int:
        if isinstance(node, (int, float)):
            return 0
        if isinstance(node, (list, tuple)):
            if node and isinstance(node[0], (int, float)):
                return 1
            return sum(walk(child) for child in node)
        return 0

    if not isinstance(geometry, dict):
        return 0
    if geometry.get("type") == "GeometryCollection":
        return sum(count_vertices(g) for g in geometry.get("geometries", []))
    return walk(geometry.get("coordinates", []))


def check_geometry_size(geometry: dict) -> None:
    """Reject absurdly detailed polygons before they reach shapely or the DB."""
    if MAX_GEOMETRY_VERTICES <= 0:
        return
    n = count_vertices(geometry)
    if n > MAX_GEOMETRY_VERTICES:
        raise HTTPException(
            413,
            f"geometry has {n:,} vertices, above the {MAX_GEOMETRY_VERTICES:,} limit",
        )


def check_import_size(feature_count: int) -> None:
    """Reject an import payload larger than the frame could plausibly be."""
    if MAX_IMPORT_FEATURES <= 0:
        return
    if feature_count > MAX_IMPORT_FEATURES:
        raise HTTPException(
            413,
            f"import has {feature_count:,} features, above the"
            f" {MAX_IMPORT_FEATURES:,} limit",
        )


def check_erase_radius(radius_m: float) -> None:
    """Reject erase circles large enough to wipe most of an city at once."""
    if MAX_ERASE_RADIUS_M <= 0:
        return
    if radius_m > MAX_ERASE_RADIUS_M:
        raise HTTPException(
            413,
            f"radius_m {radius_m:.0f} m exceeds the {MAX_ERASE_RADIUS_M:.0f} m limit",
        )


def check_batch_ids(ids: list) -> None:
    """Reject batch operations with unbounded id lists."""
    if MAX_BATCH_IDS <= 0:
        return
    if len(ids) > MAX_BATCH_IDS:
        raise HTTPException(
            413,
            f"batch has {len(ids):,} ids, above the {MAX_BATCH_IDS:,} limit",
        )


def upstream_detail(public: str, internal: str) -> str:
    """Return a safe client message; log internal detail server-side only."""
    print(f"[review_api] upstream failure: {public} {internal}")
    return public


def startup_warning() -> str | None:
    """Message to print at boot when the API is running unlocked."""
    if API_KEY:
        return None
    return (
        "[review_api] REVIEW_API_KEY is not set — mutating endpoints (scan, erase,"
        " merge, import/overwrite) accept unauthenticated requests. Fine on a"
        " laptop bound to 127.0.0.1; set REVIEW_API_KEY before exposing this port."
    )
