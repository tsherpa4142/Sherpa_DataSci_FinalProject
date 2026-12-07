"""Tests for the API key gate, rate limit, and input caps.

The property these protect: with a key configured, no unauthenticated request
can change stored data, read sensitive exports, or start a scan. Without one, the
app still works out of the box on a laptop — so both branches are exercised here.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

import api_security


@pytest.fixture(autouse=True)
def clean_limits():
    api_security.reset_rate_limits()
    yield
    api_security.reset_rate_limits()


class _Client:
    def __init__(self, host: str) -> None:
        self.host = host


class _Request:
    def __init__(self, host: str = "10.0.0.1") -> None:
        self.client = _Client(host)


# --- key gate -----------------------------------------------------------------


def test_no_key_configured_lets_everything_through(monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "")
    api_security.require_api_key("")  # must not raise
    api_security.require_api_key_if_configured("")
    assert api_security.api_key_required() is False


def test_configured_key_rejects_missing_and_wrong_headers(monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "s3cret")

    for supplied in ("", "wrong", "s3cre", "s3crett"):
        with pytest.raises(HTTPException) as exc:
            api_security.require_api_key(supplied)
        assert exc.value.status_code == 401

    api_security.require_api_key("s3cret")  # correct key passes


def test_sensitive_read_rejects_when_key_configured(monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "s3cret")
    with pytest.raises(HTTPException) as exc:
        api_security.require_api_key_if_configured("")
    assert exc.value.status_code == 401
    api_security.require_api_key_if_configured("s3cret")


def test_strict_key_required_for_non_localhost_bind(monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "")
    monkeypatch.setattr(api_security, "REVIEW_API_HOST", "0.0.0.0")
    with pytest.raises(HTTPException) as exc:
        api_security.require_api_key_strict("")
    assert exc.value.status_code == 503


def test_sanitize_schema_name():
    assert api_security.sanitize_schema_name("ann_arbor") == "ann_arbor"
    assert api_security.sanitize_schema_name(None) is None
    with pytest.raises(ValueError):
        api_security.sanitize_schema_name("public; DROP SCHEMA public")


def test_sensitive_exports_fail_closed_on_non_local_bind(monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "")
    monkeypatch.setattr(api_security, "REVIEW_API_HOST", "0.0.0.0")
    with pytest.raises(HTTPException) as exc:
        api_security.require_api_key_if_configured("")
    assert exc.value.status_code == 503


# --- rate limit ---------------------------------------------------------------


def test_scan_rate_limit_trips_then_reports_retry_after(monkeypatch):
    monkeypatch.setattr(api_security, "SCAN_RATE_PER_MIN", 3)
    req = _Request()

    for _ in range(3):
        api_security.rate_limit_scan(req)

    with pytest.raises(HTTPException) as exc:
        api_security.rate_limit_scan(req)
    assert exc.value.status_code == 429
    assert int(exc.value.headers["Retry-After"]) >= 1


def test_mutation_rate_limit_trips(monkeypatch):
    monkeypatch.setattr(api_security, "MUTATION_RATE_PER_MIN", 2)
    req = _Request()
    api_security.rate_limit_mutation(req)
    api_security.rate_limit_mutation(req)
    with pytest.raises(HTTPException) as exc:
        api_security.rate_limit_mutation(req)
    assert exc.value.status_code == 429


def test_rate_limit_is_per_client(monkeypatch):
    monkeypatch.setattr(api_security, "SCAN_RATE_PER_MIN", 1)
    api_security.rate_limit_scan(_Request("10.0.0.1"))
    api_security.rate_limit_scan(_Request("10.0.0.2"))  # a different reviewer is unaffected

    with pytest.raises(HTTPException):
        api_security.rate_limit_scan(_Request("10.0.0.1"))


def test_rate_limit_window_expires(monkeypatch):
    monkeypatch.setattr(api_security, "SCAN_RATE_PER_MIN", 1)
    clock = [1_000.0]
    monkeypatch.setattr(api_security.time, "monotonic", lambda: clock[0])

    req = _Request()
    api_security.rate_limit_scan(req)
    clock[0] += 61.0
    api_security.rate_limit_scan(req)  # old hit has aged out


# --- input caps ---------------------------------------------------------------


def test_scan_bbox_area_cap(monkeypatch):
    monkeypatch.setattr(api_security, "MAX_SCAN_AREA_KM2", 1.0)

    api_security.check_scan_bbox((-83.71, 42.25, -83.705, 42.255))  # ~0.3 km²

    with pytest.raises(HTTPException) as exc:
        api_security.check_scan_bbox((-83.9, 42.15, -83.7, 42.35))
    assert exc.value.status_code == 413


def test_erase_radius_cap(monkeypatch):
    monkeypatch.setattr(api_security, "MAX_ERASE_RADIUS_M", 100.0)
    api_security.check_erase_radius(50)
    with pytest.raises(HTTPException) as exc:
        api_security.check_erase_radius(200)
    assert exc.value.status_code == 413


def test_batch_ids_cap(monkeypatch):
    monkeypatch.setattr(api_security, "MAX_BATCH_IDS", 3)
    api_security.check_batch_ids([1, 2, 3])
    with pytest.raises(HTTPException) as exc:
        api_security.check_batch_ids([1, 2, 3, 4])
    assert exc.value.status_code == 413


def test_vertex_count_walks_nested_rings():
    polygon = {
        "type": "Polygon",
        "coordinates": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]],
    }
    assert api_security.count_vertices(polygon) == 5

    multi = {"type": "MultiPolygon", "coordinates": [polygon["coordinates"]] * 3}
    assert api_security.count_vertices(multi) == 15


def test_geometry_vertex_cap(monkeypatch):
    monkeypatch.setattr(api_security, "MAX_GEOMETRY_VERTICES", 10)
    ring = [[0.0, float(i)] for i in range(50)]
    with pytest.raises(HTTPException) as exc:
        api_security.check_geometry_size({"type": "Polygon", "coordinates": [ring]})
    assert exc.value.status_code == 413


def test_import_feature_cap(monkeypatch):
    monkeypatch.setattr(api_security, "MAX_IMPORT_FEATURES", 5)
    api_security.check_import_size(5)
    with pytest.raises(HTTPException):
        api_security.check_import_size(6)


# --- leak protection ----------------------------------------------------------


def test_upstream_detail_never_echoes_internal_urls(monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "s3cret")
    msg = api_security.upstream_detail("backend unreachable.", "http://10.0.0.5:8000 refused")
    assert "10.0.0.5" not in msg

    monkeypatch.setattr(api_security, "API_KEY", "")
    msg = api_security.upstream_detail("backend unreachable.", "http://10.0.0.5:8000 refused")
    assert "10.0.0.5" not in msg


def test_startup_warns_only_when_unlocked(monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "")
    assert "REVIEW_API_KEY" in (api_security.startup_warning() or "")
    monkeypatch.setattr(api_security, "API_KEY", "s3cret")
    assert api_security.startup_warning() is None


# --- wired into the real app --------------------------------------------------

MUTATING_ROUTES = [
    ("/api/detections/1/confirm", {}),
    ("/api/detections/1/reject", {}),
    ("/api/detections/1/restore", {}),
    ("/api/detections/confirm-batch", {"ids": [1]}),
    ("/api/detections/erase-circle", {"center": [42.25, -83.7], "radius_m": 10}),
    ("/api/scans/1/undo", {}),
    ("/api/detections/merge", {"ids": [1, 2]}),
    ("/api/detections/manual", {"geometry": {"type": "Polygon", "coordinates": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]]}}),
    ("/api/detections/import", {"collection": {"type": "FeatureCollection", "features": []}}),
    ("/api/review", {"candidate_id": 1, "status": "confirmed"}),
    ("/api/frame/rebuild", {}),
    ("/api/scan", {"bbox": [-83.71, 42.25, -83.705, 42.255], "center": [42.25, -83.7], "radius_m": 50}),
    ("/api/paint", {"center": [42.25, -83.7]}),
    ("/api/jobs/scan", {"bbox": [-83.71, 42.25, -83.705, 42.255], "center": [42.25, -83.7], "radius_m": 50}),
    ("/api/ai-review/building-checks/1/dismiss", {}),
    ("/api/grid-review/sections/test-cell/complete", {}),
    ("/api/grid-review/sections/test-cell/ai-reviewed", {}),
    ("/api/grid-review/sections/test-cell/community-flag", {}),
    ("/api/grid-review/sections/test-cell/community-reviewed", {}),
    ("/api/grid-review/sections/test-cell/community-clear", {}),
]

SENSITIVE_READ_ROUTES = [
    "/api/detections?status=confirmed",
    "/api/households",
    "/api/households.csv",
    "/api/candidates",
    "/api/jobs",
    "/api/detections/export/confirmed.csv",
]


@pytest.fixture()
def client(tmp_db):
    from fastapi.testclient import TestClient

    import review_api

    return TestClient(review_api.app)


@pytest.mark.parametrize("path,body", MUTATING_ROUTES)
def test_mutating_routes_reject_unauthenticated_calls(client, monkeypatch, path, body):
    monkeypatch.setattr(api_security, "API_KEY", "s3cret")
    assert client.post(path, json=body).status_code == 401


@pytest.mark.parametrize("path", SENSITIVE_READ_ROUTES)
def test_sensitive_reads_reject_without_key(client, monkeypatch, path):
    monkeypatch.setattr(api_security, "API_KEY", "s3cret")
    assert client.get(path).status_code == 401


def test_public_routes_stay_open_with_a_key_set(client, monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "s3cret")
    for path in ("/api/health", "/api/detection-stats?light=1", "/api/coverage", "/api/stats"):
        assert client.get(path).status_code == 200


def test_import_overwrite_requires_confirmation(client, monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "")
    body = {
        "collection": {"type": "FeatureCollection", "features": []},
        "mode": "overwrite",
        "confirm_overwrite": False,
    }
    assert client.post("/api/detections/import", json=body).status_code == 400


def test_agent_routes_require_key_when_configured(client, monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "s3cret")
    chat_body = {
        "session_id": "test-session",
        "message": "hello",
        "map_context": {"areaSlug": "ann_arbor"},
    }
    assert client.post("/api/agent/chat", json=chat_body).status_code == 401
    assert client.post("/api/agent/tools/invoke", json={"tool": "fly_to", "input": {}, "map_context": {}}).status_code == 401
    assert client.post("/api/agent/confirm/action-1", json={"approved": True, "map_context": {}}).status_code == 401
    assert client.post("/api/agent/cancel/test-session").status_code == 401


def test_agent_mutating_routes_are_rate_limited(client, monkeypatch):
    """Agent tools erase and merge, so they share review_api's mutation limits."""
    monkeypatch.setattr(api_security, "API_KEY", "")
    monkeypatch.setattr(api_security, "MUTATION_RATE_PER_MIN", 2)
    body = {"tool": "fly_to", "input": {"lat": 42.25, "lng": -83.7}, "map_context": {}}
    for _ in range(2):
        assert client.post("/api/agent/tools/invoke", json=body).status_code == 200
    assert client.post("/api/agent/tools/invoke", json=body).status_code == 429


def test_agent_tool_invoke_rejects_oversized_body(client, monkeypatch):
    monkeypatch.setattr(api_security, "API_KEY", "")
    monkeypatch.setattr(api_security, "MAX_REQUEST_BODY_BYTES", 200)
    body = {
        "tool": "erase_detections",
        "input": {"ids": list(range(500))},
        "map_context": {},
    }
    assert client.post("/api/agent/tools/invoke", json=body).status_code == 413
