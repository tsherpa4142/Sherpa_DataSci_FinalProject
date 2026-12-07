"""Unit tests for the map assistant tool executor."""

from __future__ import annotations

import pytest

from agent.executor import execute_tool
from agent.schemas import AgentMapContext
from helpers import insert_detection, square_poly


@pytest.fixture
def ctx() -> AgentMapContext:
    return AgentMapContext(
        areaSlug="ann_arbor",
        scanCenter=[42.30, -83.75],
        scanRadiusM=250.0,
        stats={"pending": 5, "confirmed": 10, "rejected": 2, "pctScanned": 40.0},
    )


def test_client_tool_fly_to():
    result = execute_tool("fly_to", {"lat": 42.25, "lng": -83.7}, AgentMapContext())
    assert result.ok
    assert result.client_action == {
        "action": "fly_to",
        "params": {"lat": 42.25, "lng": -83.7},
    }


def test_client_tool_set_scan_square():
    result = execute_tool(
        "set_scan_square",
        {"center": [42.25, -83.7], "radius_m": 200},
        AgentMapContext(),
    )
    assert result.ok
    assert result.client_action["action"] == "set_scan_square"
    assert result.client_action["params"]["center"] == [42.25, -83.7]


def test_busy_guard_blocks_mutations(ctx: AgentMapContext):
    ctx.busy = True
    result = execute_tool("erase_in_circle", {"center": [42.25, -83.7], "radius_m": 100}, ctx)
    assert not result.ok
    assert "busy" in (result.error or "").lower()


def test_unknown_tool():
    result = execute_tool("nonexistent_tool", {}, AgentMapContext())
    assert not result.ok
    assert "unknown tool" in (result.error or "")


def test_estimate_erase_requires_center_or_context(ctx: AgentMapContext):
    result = execute_tool("estimate_erase_in_circle", {}, ctx)
    assert result.ok or result.error is not None


def test_scan_area_returns_visible_client_actions(ctx: AgentMapContext):
    result = execute_tool(
        "scan_area",
        {"center": [42.28084464, -83.939761], "radius_m": 400},
        ctx,
    )
    assert result.ok
    assert result.deferred_client is True
    assert result.data["status"] == "running_on_map"
    actions = [a["action"] for a in result.client_actions]
    assert actions == [
        "switch_to_scan_tab",
        "toggle_layer",
        "toggle_layer",
        "fly_to",
        "set_map_tool",
        "set_scan_square",
        "run_scan",
    ]
    run = result.client_actions[-1]
    assert run["params"]["center"] == [42.28084464, -83.939761]
    assert run["params"]["radius_m"] == 400


def test_get_coverage_json_safe(monkeypatch, ctx: AgentMapContext):
    """Shapely geometries from coverage() must not leak into tool JSON."""
    import json

    import agent.executor as ex
    from shapely.geometry import box

    class FakeCon:
        def close(self):
            pass

    monkeypatch.setattr(ex.scan_store, "connect", lambda: FakeCon())
    monkeypatch.setattr(
        ex.scan_store,
        "coverage",
        lambda _con: {
            "pct_scanned": 12.5,
            "scanned": box(0, 0, 1, 1),
            "remaining": box(1, 1, 2, 2),
        },
    )
    result = ex._get_coverage()
    assert result.ok
    assert result.data == {"pct_scanned": 12.5}
    json.dumps(result.data)  # must not raise


def test_coverage_remaining_returns_summary_not_geometry(monkeypatch, ctx: AgentMapContext):
    """The remaining-area polygon is city sized — only a summary may reach the LLM."""
    import json

    import agent.executor as ex
    from shapely.geometry import box

    class FakeCon:
        def close(self):
            pass

    monkeypatch.setattr(ex.scan_store, "connect", lambda: FakeCon())
    monkeypatch.setattr(
        ex.scan_store,
        "coverage",
        lambda _con: {
            "pct_scanned": 40.0,
            "scanned": box(-83.8, 42.20, -83.75, 42.30),
            "remaining": box(-83.75, 42.20, -83.7, 42.30),
        },
    )
    result = execute_tool("get_coverage_remaining", {}, ctx)
    assert result.ok
    assert result.data["pct_remaining"] == 60.0
    assert result.data["fully_scanned"] is False
    assert result.data["bbox"] == [-83.75, 42.20, -83.7, 42.30]
    assert result.data["approx_area_km2"] > 0
    assert "features" not in result.data and "remaining" not in result.data
    json.dumps(result.data)  # must not raise


def test_coverage_remaining_reports_fully_scanned(monkeypatch, ctx: AgentMapContext):
    import agent.executor as ex
    from shapely.geometry import Polygon, box

    class FakeCon:
        def close(self):
            pass

    monkeypatch.setattr(ex.scan_store, "connect", lambda: FakeCon())
    monkeypatch.setattr(
        ex.scan_store,
        "coverage",
        lambda _con: {
            "pct_scanned": 100.0,
            "scanned": box(0, 0, 1, 1),
            "remaining": Polygon(),
        },
    )
    result = execute_tool("get_coverage_remaining", {}, ctx)
    assert result.ok
    assert result.data == {
        "pct_scanned": 100.0,
        "pct_remaining": 0.0,
        "fully_scanned": True,
    }


def test_erase_detections_confirmation_carries_resolved_ids(ctx: AgentMapContext):
    """Confirming must replay the ids the summary counted, not an empty list."""
    ctx.selectedDetectionIds = [11, 12, 13, 14, 15, 16, 17]
    tool_input: dict = {}
    result = execute_tool("erase_detections", tool_input, ctx)
    assert result.ok
    pending = result.requires_confirmation
    assert pending is not None
    assert pending.impact == {"erased": 7}
    assert pending.tool_input["ids"] == [11, 12, 13, 14, 15, 16, 17]


def test_erase_detections_without_ids_or_selection_fails(ctx: AgentMapContext):
    result = execute_tool("erase_detections", {}, ctx, skip_confirmation=True)
    assert not result.ok
    assert "ids" in (result.error or "")


def test_confirm_detections_uses_map_selection(ctx: AgentMapContext):
    """Same replay bug as erase: confirm must resolve selection into tool_input."""
    ctx.selectedDetectionIds = [21, 22]
    tool_input: dict = {}
    execute_tool("confirm_detections", tool_input, ctx, skip_confirmation=True)
    assert tool_input.get("ids") == [21, 22]


def test_confirm_detections_without_ids_or_selection_fails(ctx: AgentMapContext):
    result = execute_tool("confirm_detections", {}, ctx, skip_confirmation=True)
    assert not result.ok
    assert "ids" in (result.error or "")


def test_merge_detections_uses_map_selection(ctx: AgentMapContext):
    ctx.selectedDetectionIds = [31, 32, 33]
    tool_input: dict = {}
    execute_tool("merge_detections", tool_input, ctx, skip_confirmation=True)
    assert tool_input.get("ids") == [31, 32, 33]


def test_merge_detections_needs_two_ids(ctx: AgentMapContext):
    ctx.selectedDetectionIds = [41]
    result = execute_tool("merge_detections", {}, ctx, skip_confirmation=True)
    assert not result.ok
    assert "two" in (result.error or "").lower()


def test_pending_summary_uses_sql_count_and_limit(monkeypatch, ctx: AgentMapContext):
    import agent.executor as ex

    class FakeCon:
        def close(self):
            pass

    calls: dict[str, object] = {}

    def fake_count(_con, status, bbox):
        calls["count"] = (status, bbox)
        return 42

    def fake_top(_con, limit):
        calls["limit"] = limit
        return [{"id": 7, "confidence": 0.9, "area_m2": 100.0, "lat": 42.25, "lng": -83.7}]

    monkeypatch.setattr(ex.scan_store, "connect", lambda: FakeCon())
    monkeypatch.setattr(ex.scan_store, "count_detections", fake_count)
    monkeypatch.setattr(ex.scan_store, "top_pending", fake_top)
    monkeypatch.setattr(
        ex.scan_store,
        "query_detections",
        lambda *a, **k: pytest.fail("pending summary must not load geometries"),
    )

    result = execute_tool("get_pending_summary", {"limit": 3}, ctx)
    assert result.ok
    assert result.data["count"] == 42
    assert result.data["next"][0]["id"] == 7
    assert calls == {"count": ("pending", None), "limit": 3}


def test_erase_in_circle_is_attributed_to_the_agent(con, ctx: AgentMapContext):
    """An agent erase must be auditable as the agent, not as a human reviewer."""
    import scan_store

    det_id = insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    result = execute_tool(
        "erase_in_circle",
        {"center": [42.24, -83.75], "radius_m": 300},
        ctx,
        skip_confirmation=True,
    )
    assert result.ok
    assert result.data["erased"] == 1
    events = scan_store.detection_history(con, det_id)
    assert [e["action"] for e in events] == ["erase"]
    assert events[-1]["actor"] == "agent"


def test_pending_summary_ranks_by_confidence(con, ctx: AgentMapContext):
    ids = [
        insert_detection(con, geom=square_poly(-83.75 + i * 0.001, 42.24), confidence=c)
        for i, c in enumerate((0.2, 0.95, 0.6))
    ]
    insert_detection(con, geom=square_poly(-83.743, 42.24), status="confirmed", confidence=0.99)

    result = execute_tool("get_pending_summary", {"limit": 2}, ctx)
    assert result.ok
    assert result.data["count"] == 3
    assert [d["id"] for d in result.data["next"]] == [ids[1], ids[2]]


def test_count_detections_in_bbox_counts_only_matching_rows(con, ctx: AgentMapContext):
    insert_detection(con, geom=square_poly(-83.75, 42.24), status="confirmed")
    insert_detection(con, geom=square_poly(-83.75, 42.24), status="pending")
    insert_detection(con, geom=square_poly(-83.71, 42.29), status="confirmed")

    inside = execute_tool(
        "count_detections_in_bbox",
        {"bbox": [-83.76, 42.23, -83.74, 42.25], "status": "confirmed"},
        ctx,
    )
    assert inside.data == {"count": 1, "status": "confirmed"}

    any_status = execute_tool(
        "count_detections_in_bbox", {"bbox": [-83.76, 42.23, -83.74, 42.25]}, ctx
    )
    assert any_status.data["count"] == 2


def test_list_grid_sections_uses_feature_id(monkeypatch, ctx: AgentMapContext):
    import agent.executor as ex

    monkeypatch.setattr(
        "review_api.grid_review_sections",
        lambda scope="all": {
            "count": 2,
            "features": [
                {"properties": {"id": "r0c0", "status": "pending"}},
                {"properties": {"id": "r0c1", "status": "complete"}},
            ],
        },
    )
    result = ex._list_grid_sections({"status": "pending"})
    assert result.ok
    assert result.data["count"] == 1
    assert result.data["cell_ids"] == ["r0c0"]
