"""Manage pooled PostGIS connections for the review API and command-line tools.

Each pool has a fixed schema search path. Geometries cross the API boundary
as WGS 84 GeoJSON. Metric calculations use UTM zone 17N for Ann Arbor."""
from __future__ import annotations

import threading
from typing import cast

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

import api_security
import areas
import config

# SELECT fragment: turns the geometry column back into the GeoJSON text every
# caller already expects in row["geometry"].
GEOM_READ = "ST_AsGeoJSON(geom) AS geometry"
GEOM_READ_EDITED = "ST_AsGeoJSON(edited_geom) AS edited_geometry"

# INSERT/UPDATE fragment: wraps a GeoJSON text parameter into a valid PostGIS
# geometry. ST_MakeValid repairs the same self-intersecting-polygon cases
# scan_store._repair_polygon already guards against in Python; belt and suspenders
# because a handful of legacy rows only get caught here.
GEOM_WRITE = "ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))"

# Bound the startup probe when a database endpoint is unreachable.
CONNECT_TIMEOUT_S = 8


def friendly_db_error(exc: BaseException) -> str:
    """Turn a raw psycopg / libpq failure into a one-line UI message.

    Why: OperationalError for a remote pooler auth failure lists every IP the
    client tried (often twice), so dumping ``str(exc)`` into the Scan panel
    floods the sidebar with "password authentication failed" spam. Callers still
    log the full exception server-side.
    """
    text = str(exc).strip() or exc.__class__.__name__
    low = text.lower()
    if "password authentication failed" in low:
        return (
            "Database password authentication failed. For local mode set DATABASE_MODE=local, "
            "run npm run db:start, then npm run dev."
        )
    if "tenant/user" in low and "not found" in low:
        return (
            "Database tenant or user not found. For this project use DATABASE_MODE=local "
            "and npm run db:start."
        )
    if "could not translate host name" in low or "name or service not known" in low:
        return "Database host could not be resolved. Run npm run db:start for the local instance."
    if "connection refused" in low:
        return "Database connection refused. Run npm run db:start (or npm run dev)."
    if "timeout" in low or "timed out" in low:
        return "Database connection timed out. Check that local Postgres is running."
    if "ssl" in low and ("required" in low or "error" in low):
        return "Database SSL error. Local mode uses the Unix socket; set DATABASE_MODE=local."
    if "multiple connection attempts failed" in low or "connection failed" in low:
        # Collapse the multi-IP dump into something a human can read.
        if "password authentication failed" in low:
            return friendly_db_error(RuntimeError("password authentication failed"))
        if "tenant/user" in low and "not found" in low:
            return friendly_db_error(RuntimeError("tenant/user not found"))
        return "Could not connect to the database. Run npm run db:start, then npm run dev."
    # Keep short unknown errors; truncate multi-line libpq dumps.
    first = text.strip().splitlines()[0].strip()
    if len(first) > 240:
        first = first[:237] + "…"
    return first


def database_url_startup_warning(url: str | None = None) -> str | None:
    """Check missing or malformed connection settings without opening a connection."""
    raw = (url if url is not None else config.DATABASE_URL) or ""
    if not raw.strip():
        if config.DATABASE_MODE == "supabase":
            return "[review_api] SUPABASE_DB_URL is not set for DATABASE_MODE=supabase."
        return "[review_api] DATABASE_URL is not set. Run npm run db:start for local mode."
    try:
        params = conninfo_to_dict(raw)
    except psycopg.ProgrammingError:
        return "[review_api] DATABASE_URL could not be parsed."

    # The shared pooler needs the project reference in the role name to route
    # the connection. A direct connection uses its project-specific hostname.
    host = params.get("host", "").lower()
    if host.endswith(".pooler.supabase.com") and params.get("user", "") in ("", "postgres"):
        return "[review_api] Use the pooler username postgres.<project-ref> from the connection settings."
    return None


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def database_target(url: str | None = None) -> dict:
    """Classify DATABASE_URL as the app-owned database or a copy on this machine.

    The app-owned socket is writable, and an unrecognized local copy remains
    read-only. The result is safe to show in the UI and in /api/health.
    """
    raw = url if url is not None else (config.DATABASE_URL or "")
    if config.is_managed_local_database(raw):
        return {"kind": "local", "label": "Local Ann Arbor PostGIS", "writes_allowed": True}
    if not raw:
        return {"kind": "unset", "label": "DATABASE_URL is not set", "writes_allowed": False}
    try:
        hosts = [h.strip().lower() for h in (conninfo_to_dict(raw).get("host") or "").split(",")]
    except psycopg.ProgrammingError:
        return {"kind": "unset", "label": "DATABASE_URL could not be parsed", "writes_allowed": False}
    if all(not h or h in _LOCAL_HOSTS or h.startswith("/") for h in hosts):
        return {
            "kind": "local",
            "label": "Local database on this computer (not shared)",
            "writes_allowed": bool(config.ALLOW_LOCAL_DATABASE),
        }
    return {
        "kind": "shared",
        "label": "Remote Postgres database",
        "writes_allowed": True,
    }


def local_write_block_reason() -> str | None:
    """Why edits must be refused right now, or None when they are safe."""
    target = database_target()
    if target["writes_allowed"] or target["kind"] == "unset":
        # "unset" already fails in connect() with its own message.
        return None
    return (
        "Edits are blocked for this local database copy. Run npm run db:start "
        "to use the app-owned PostGIS database under .local-db/."
    )


def require_writable_database() -> None:
    """Refuse writes to local copies outside the app-managed database."""
    reason = local_write_block_reason()
    if reason:
        from fastapi import HTTPException

        raise HTTPException(409, reason)


# One pool per search_path. A ann_arbor (`public`) connection must never be handed
# to a pytest schema or to another area — the path is fixed when the connection
# is opened, so the pool key is the schema name.
_pools: dict[str, ConnectionPool] = {}
_pools_lock = threading.Lock()
# Schemas whose relations we have already confirmed. Failures are not cached,
# so a missing area still raises on the next request.
_schema_ready: set[str] = set()
_schema_lock = threading.Lock()

_SCHEMA_RELATIONS = (
    "candidate", "review", "scanned_area", "detection", "detection_event",
    "household", "frame_build", "ai_building_check", "ai_duplicate_check",
    "grid_review_section", "grid_community_review", "paint_later_point",
    "v_frame_drift", "v_rejected_without_reason",
)


class _PooledConnection:
    """psycopg connection whose ``close()`` returns it to the pool.

    Call sites already ``try/finally: con.close()``. Closing the raw connection
    would throw away the pool; this wrapper rolls back any leftover transaction
    and checks the connection back in.
    """

    def __init__(self, pool: ConnectionPool, conn: psycopg.Connection):
        self._pool = pool
        self._conn = conn
        self._returned = False

    def close(self) -> None:
        if self._returned:
            return
        self._returned = True
        try:
            self._conn.rollback()
        except Exception:
            try:
                self._conn.close()
            except Exception:
                pass
        try:
            self._pool.putconn(self._conn)
        except Exception:
            try:
                self._conn.close()
            except Exception:
                pass

    def __getattr__(self, name: str):
        return getattr(self._conn, name)

    def __enter__(self):
        return self

    def __exit__(self, *_exc: object) -> bool:
        self.close()
        return False


def _pool_key(schema: str | None) -> str:
    """Identify the correct connection pool for the selected database and area schema."""
    return schema or "public"


def _pool_for(schema: str | None) -> ConnectionPool:
    """Return the process-wide pool whose connections use this search_path."""
    key = _pool_key(schema)
    with _pools_lock:
        pool = _pools.get(key)
        if pool is None:
            # Some hosts install PostGIS into `extensions`, not `public`, so every
            # override has to carry it or ST_* disappears the moment a non-public
            # schema is selected.
            options = f"-c search_path={schema or 'public'},public,extensions"
            managed_local = config.is_managed_local_database(config.DATABASE_URL)
            pool = ConnectionPool(
                config.DATABASE_URL,
                min_size=0,
                max_size=8,
                timeout=CONNECT_TIMEOUT_S,
                kwargs={
                    "row_factory": dict_row,
                    "options": options,
                    "connect_timeout": CONNECT_TIMEOUT_S,
                    **({} if (managed_local or config.ALLOW_LOCAL_DATABASE or config.DATABASE_SCHEMA) else {"sslmode": "require"}),
                },
                open=True,
                check=ConnectionPool.check_connection if managed_local else None,
                name=f"cv-{key}",
                # Don't grow a background fleet of idle connections in tests.
                num_workers=1,
            )
            _pools[key] = pool
        return pool


def close_pools() -> None:
    """Shut pool worker threads down. Tests call this at session end."""
    with _pools_lock:
        pools = list(_pools.values())
        _pools.clear()
        _schema_ready.clear()
    for pool in pools:
        pool.close()


def _assert_schema_ready(con: psycopg.Connection, schema: str) -> None:
    """Reject incomplete application schemas before issuing a query.

    The catalog check runs once per schema. A later checkout from the same pool
    already has the right search_path, so it skips the extra round trip.
    """
    if schema in _schema_ready:
        return
    with _schema_lock:
        if schema in _schema_ready:
            return
        actual_schema = con.execute("SELECT current_schema() AS name").fetchone()["name"]
        if actual_schema != schema:
            raise RuntimeError(
                f"Database schema {schema!r} is incomplete or unavailable; refusing public fallback."
            )
        missing = con.execute(
            "SELECT name FROM unnest(%s::text[]) AS name "
            "WHERE to_regclass(format('%%I.%%I', %s::text, name)) IS NULL",
            (list(_SCHEMA_RELATIONS), schema),
        ).fetchall()
        if not missing and schema == config.STUDY_SCHEMA:
            identity = con.execute("SELECT identity FROM deployment_identity").fetchone()
            if not identity or identity["identity"] != "ann-arbor-footprints-v1":
                raise RuntimeError("The database is missing the Ann Arbor deployment identity.")
        con.commit()
        if missing:
            names = ", ".join(row["name"] for row in missing)
            remedy = (
                "Maintainer: npm run db:review-updates -- --apply with shared database owner credentials; then retry."
                if {row["name"] for row in missing} <= {"grid_community_review", "paint_later_point"}
                else "Apply SQL migrations under db_schema/migrations/."
            )
            raise RuntimeError(f"Database schema {schema!r} missing: {names}. {remedy}")
        _schema_ready.add(schema)


def connect() -> psycopg.Connection:
    """Check out a connection to the PostGIS database.

    Why: Every API handler and script needs one of these instead of a SQLite
    file. Row access is dict-like (``r["col"]``), matching the old sqlite3.Row
    call sites so most of the port is a SQL-syntax change, not a data-shape one.
    Raises: RuntimeError if SUPABASE_DB_URL is not set (almost always means .env
    was not sourced into this process's environment — see config.DATABASE_URL).
    Raises: RuntimeError with a short message when libpq/psycopg cannot connect
    (auth, DNS, timeout) — full exception still chained for server logs.

    Test isolation: if ``config.DATABASE_SCHEMA`` is set (pytest's conftest sets
    it, the same way it used to monkeypatch ``config.DB_PATH`` to a tmp SQLite
    file), the connection's search_path is pointed at that schema first, so
    every unqualified table name in scan_store.py / review_api.py transparently
    hits the test schema instead of the real ``public`` data. No SQL in this
    codebase needed to change to support that.

    Multi-area: when ``config.DATABASE_SCHEMA`` is unset (the normal case
    outside tests), the schema falls back to the *current request's* area —
    see areas.py. This is how ann_arbor and Ann Arbor end up in physically
    separate schemas without a single query in scan_store.py knowing an area
    exists: ann_arbor's Area.schema is None, so this still resolves to no
    override at all, identical to before areas.py existed.
    """
    if not config.DATABASE_URL:
        raise RuntimeError(
            "Set SUPABASE_URL and SUPABASE_DB_URL in .env, then restart with "
            "npm run dev. See the setup instructions in README.md."
        )
    if not (config.is_managed_local_database(config.DATABASE_URL) or config.ALLOW_LOCAL_DATABASE or config.DATABASE_SCHEMA):
        config.require_dedicated_project(config.DATABASE_URL)
    schema = config.DATABASE_SCHEMA or areas.current_area().schema
    try:
        schema = api_security.sanitize_schema_name(schema)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    # Callers still write ``con.close()``. That returns the connection to this
    # schema's pool instead of dropping the TCP session.
    pool = _pool_for(schema)
    raw: psycopg.Connection | None = None
    try:
        raw = pool.getconn(timeout=CONNECT_TIMEOUT_S)
        _assert_schema_ready(raw, schema or "public")
        return cast(psycopg.Connection, _PooledConnection(pool, raw))
    except RuntimeError:
        if raw is not None:
            _release_failed(pool, raw)
        raise
    except PoolTimeout as exc:
        if config.is_managed_local_database(config.DATABASE_URL):
            raise RuntimeError("Local PostGIS is unavailable. Run npm run db:start and retry.") from exc
        raise RuntimeError(
            "Database connection timed out. Check network access to SUPABASE_DB_URL host."
        ) from exc
    except psycopg.Error as exc:
        if raw is not None:
            _release_failed(pool, raw)
        raise RuntimeError(friendly_db_error(exc)) from exc


def _release_failed(pool: ConnectionPool, raw: psycopg.Connection) -> None:
    """Return a connection that failed checkout checks, or drop it if broken."""
    try:
        raw.rollback()
    except Exception:
        try:
            raw.close()
        except Exception:
            pass
    try:
        pool.putconn(raw)
    except Exception:
        try:
            raw.close()
        except Exception:
            pass


def placeholders(n: int) -> str:
    """``%s,%s,%s`` for an ``n``-item ``IN (...)`` clause.

    Why: SQLite code built these with ``",".join("?" * len(ids))``; psycopg
    placeholders are ``%s``, and unlike sqlite3, psycopg will not accept a bare
    list as the parameter sequence for a variable-length IN — the placeholders
    have to be spelled out same as before, just with the new marker.
    """
    return ",".join(["%s"] * n)
