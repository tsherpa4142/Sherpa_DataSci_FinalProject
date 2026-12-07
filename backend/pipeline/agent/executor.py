"""Execute agent tools against existing scan_store / review_api logic."""

from __future__ import annotations

import math
import os
import uuid
from typing import Any, Callable

import api_security
import db
import scan_store
from agent.schemas import AgentMapContext, PendingConfirmation, ToolResult
from agent.tools import CLIENT_TOOLS, DESTRUCTIVE_TOOLS

# Everything else writes to the database, so it is refused on a local copy
# (db.local_write_block_reason). New read-only tools belong here.
READ_ONLY_TOOLS = frozenset(
    {
        "get_detection_stats",
        "get_coverage",
        "get_coverage_remaining",
        "count_detections_in_bbox",
        "get_grid_summary",
        "list_grid_sections",
        "get_next_pending_grid_cell",
        "estimate_erase_in_circle",
        "get_pending_summary",
        "review_next_pending",
        "resolve_place",
        "focus_ai_flag",
        "get_job_status",
        "list_recent_jobs",
        "get_ai_building_flags",
        "get_ai_duplicate_pairs",
        "focus_detection",
    }
)

AGENT_AUTO_ERASE_MAX = int(os.environ.get("AGENT_AUTO_ERASE_MAX", "5"))
AGENT_CONFIRM_ERASE_MIN = int(os.environ.get("AGENT_CONFIRM_ERASE_MIN", "10"))
AGENT_CONFIRM_SCAN_BATCH_MIN = int(os.environ.get("AGENT_CONFIRM_SCAN_BATCH_MIN", "3"))
AGENT_ACTOR = "agent"


def _circle_bbox(center: list[float], radius_m: float) -> list[float]:
    """Turn a center point and a distance in meters into west/south/east/north map bounds."""
    lat, lng = center[0], center[1]
    d_lat = radius_m / 111320.0
    d_lng = radius_m / (111320.0 * math.cos(math.radians(lat)))
    return [lng - d_lng, lat - d_lat, lng + d_lng, lat + d_lat]


def _resolve_square_from_context(ctx: AgentMapContext) -> tuple[list[float], list[float], float] | None:
    """Use the square currently placed on the map when the request did not provide one."""
    if ctx.activeScanSquare:
        c = ctx.activeScanSquare.get("center") or ctx.activeScanSquare.get("center")
        if isinstance(c, list) and len(c) == 2:
            r = float(ctx.activeScanSquare.get("radiusM") or ctx.activeScanSquare.get("radius_m") or ctx.scanRadiusM)
            return _circle_bbox(c, r), c, r
    if ctx.scanCenter and len(ctx.scanCenter) == 2:
        r = float(ctx.scanRadiusM or 250)
        return _circle_bbox(ctx.scanCenter, r), ctx.scanCenter, r
    return None


ProgressCallback = Callable[[str, str, dict], None]


def execute_tool(
    name: str,
    tool_input: dict,
    ctx: AgentMapContext,
    *,
    skip_confirmation: bool = False,
    on_progress: ProgressCallback | None = None,
) -> ToolResult:
    """Run one tool; may return a pending confirmation instead of mutating."""
    if ctx.busy and name not in {"get_detection_stats", "get_coverage", "get_job_status", "list_recent_jobs"}:
        return ToolResult(ok=False, error="App is busy (scan/paint/merge in progress). Try again shortly.")

    if name in CLIENT_TOOLS:
        return _client_tool(name, tool_input)

    if name not in READ_ONLY_TOOLS:
        blocked = db.local_write_block_reason()
        if blocked:
            return ToolResult(ok=False, error=blocked)

    if name in DESTRUCTIVE_TOOLS and not skip_confirmation:
        pending = _maybe_require_confirmation(name, tool_input, ctx)
        if pending:
            return ToolResult(ok=True, requires_confirmation=pending)

    try:
        if name == "get_detection_stats":
            return _get_detection_stats(tool_input)
        if name == "get_coverage":
            return _get_coverage()
        if name == "get_coverage_remaining":
            return _get_coverage_remaining()
        if name == "count_detections_in_bbox":
            return _count_detections(tool_input)
        if name == "get_grid_summary":
            return _grid_summary()
        if name == "list_grid_sections":
            return _list_grid_sections(tool_input)
        if name == "get_next_pending_grid_cell":
            return _grid_next()
        if name == "estimate_erase_in_circle":
            return _estimate_erase(tool_input, ctx)
        if name == "erase_in_circle":
            return _erase_circle(tool_input, ctx)
        if name == "erase_detections":
            ids = _resolve_batch_ids(tool_input, ctx)
            if not ids:
                return ToolResult(ok=False, error="no detection ids to reject")
            return _batch_status(tool_input, "rejected")
        if name == "confirm_detections":
            ids = _resolve_batch_ids(tool_input, ctx)
            if not ids:
                return ToolResult(ok=False, error="no detection ids to confirm")
            return _batch_status(tool_input, "confirmed")
        if name == "merge_detections":
            ids = _resolve_batch_ids(tool_input, ctx)
            if len(ids) < 2:
                return ToolResult(ok=False, error="need at least two detection ids to merge")
            return _merge(tool_input)
        if name == "complete_grid_cell":
            return _complete_grid(tool_input)
        if name == "reopen_grid_cell":
            return _reopen_grid(tool_input)
        if name == "scan_area":
            return _scan_area(tool_input, ctx, on_progress)
        if name == "scan_multiple_squares":
            return _scan_multiple(tool_input, ctx, on_progress)
        if name == "scan_viewport":
            return _scan_viewport(tool_input, ctx, on_progress)
        if name == "get_pending_summary":
            return _get_pending_summary(tool_input)
        if name == "review_next_pending":
            return _review_next_pending(tool_input, ctx)
        if name == "resolve_place":
            return _resolve_place(tool_input, ctx)
        if name == "focus_ai_flag":
            return _focus_ai_flag(tool_input)
        if name == "get_job_status":
            return _job_status(tool_input)
        if name == "list_recent_jobs":
            return _list_jobs(tool_input)
        if name == "get_ai_building_flags":
            return _ai_flags(tool_input)
        if name == "get_ai_duplicate_pairs":
            return _ai_duplicates(tool_input)
        return ToolResult(ok=False, error=f"unknown tool {name!r}")
    except Exception as exc:  # noqa: BLE001
        return ToolResult(ok=False, error=str(exc))


def _client_tool(name: str, tool_input: dict) -> ToolResult:
    """Return a browser action rather than changing the server database."""
    action_map = {
        "set_scan_square": "set_scan_square",
        "add_scan_squares": "add_planned_squares",
        "fly_to": "fly_to",
        "focus_detection": "focus_detection",
        "select_grid_cell": "select_grid_cell",
        "enable_grid_review_mode": "enable_grid_review",
        "set_map_tool": "set_map_tool",
        "toggle_layer": "toggle_layer",
    }
    action = action_map.get(name, name)
    params: dict[str, Any] = dict(tool_input)
    if name == "focus_detection" and "detection_id" in params:
        params["id"] = params.pop("detection_id")
    return ToolResult(ok=True, client_action={"action": action, "params": params})


def _maybe_require_confirmation(
    name: str, tool_input: dict, ctx: AgentMapContext
) -> PendingConfirmation | None:
    """Describe the affected work and pause larger operations for explicit approval."""
    impact: dict = {}
    summary = ""
    if name == "erase_in_circle":
        est = _estimate_erase(tool_input, ctx)
        count = est.data.get("count", 0)
        impact = {"erased": count}
        summary = f"Reject {count} structure(s) in the selected circle"
        if count <= AGENT_AUTO_ERASE_MAX:
            return None
        if count >= AGENT_CONFIRM_ERASE_MIN or count > AGENT_AUTO_ERASE_MAX:
            pass
        else:
            return None
    elif name == "erase_detections":
        ids = _resolve_batch_ids(tool_input, ctx)
        count = len(ids)
        impact = {"erased": count}
        summary = f"Reject {count} selected structure(s)"
        if count <= AGENT_AUTO_ERASE_MAX:
            return None
    elif name == "scan_multiple_squares":
        squares = tool_input.get("squares") or ctx.plannedSquares
        count = len(squares)
        impact = {"squares": count}
        summary = f"Run {count} sequential scans"
        if count < AGENT_CONFIRM_SCAN_BATCH_MIN:
            return None
    else:
        return None

    return PendingConfirmation(
        action_id=str(uuid.uuid4()),
        tool=name,
        tool_input=tool_input,
        summary=summary,
        impact=impact,
        created_at=__import__("time").time(),
    )


def _resolve_batch_ids(tool_input: dict, ctx: AgentMapContext) -> list[int]:
    """Resolve batch ids from the call or the map selection, once.

    Written back into ``tool_input`` because a confirmation is replayed later
    (``POST /api/agent/confirm/{action_id}``) from the stored tool_input: the
    map context on that second request no longer carries the selection, so an
    unresolved list would confirm as "reject 4 buildings" and erase nothing.
    """
    ids = list(tool_input.get("ids") or ctx.selectedDetectionIds or [])
    tool_input["ids"] = ids
    return ids


def _get_detection_stats(tool_input: dict) -> ToolResult:
    """Read building counts; light mode avoids expensive map-wide geometry calculations."""
    light = bool(tool_input.get("light", True))
    con = scan_store.connect()
    try:
        data = scan_store.stats(con, light=light)
    finally:
        con.close()
    return ToolResult(data={"stats": data})


def _get_coverage() -> ToolResult:
    """Return how much of the study area has been scanned without sending geometry objects to chat."""
    con = scan_store.connect()
    try:
        cov = scan_store.coverage(con)
    finally:
        con.close()
    # coverage() embeds Shapely geometries — never put those in tool JSON.
    return ToolResult(data={"pct_scanned": cov.get("pct_scanned")})


def _get_coverage_remaining() -> ToolResult:
    """Summarize unscanned land without sending an city-sized polygon to the model."""
    con = scan_store.connect()
    try:
        cov = scan_store.coverage(con)
    finally:
        con.close()
    # The remaining polygon is an city-sized multipolygon — tens of thousands
    # of vertices the LLM cannot use and would pay for. Summarise it instead.
    pct_scanned = cov.get("pct_scanned")
    remaining = cov.get("remaining")
    empty = remaining is None or remaining.is_empty
    data: dict[str, Any] = {
        "pct_scanned": pct_scanned,
        "pct_remaining": (
            None if pct_scanned is None else round(max(0.0, 100.0 - pct_scanned), 2)
        ),
        "fully_scanned": empty,
    }
    if not empty:
        west, south, east, north = remaining.bounds
        data["bbox"] = [round(west, 6), round(south, 6), round(east, 6), round(north, 6)]
        # metrics() projects to metres with the same transformer coverage uses.
        data["approx_area_km2"] = round(scan_store.metrics(remaining)[0] / 1_000_000.0, 2)
        data["parts"] = len(getattr(remaining, "geoms", [remaining]))
    return ToolResult(data=data)


def _count_detections(tool_input: dict) -> ToolResult:
    """Count matching buildings inside the requested map bounds directly in the database."""
    bbox = tool_input.get("bbox")
    status = tool_input.get("status")
    if not bbox or len(bbox) != 4:
        return ToolResult(ok=False, error="bbox must be [west, south, east, north]")
    con = scan_store.connect()
    try:
        n = scan_store.count_detections(con, status, tuple(bbox))
    finally:
        con.close()
    return ToolResult(data={"count": n, "status": status})


def _grid_summary() -> ToolResult:
    """Read shared progress for the scanned-cell review grid."""
    import review_api as ra

    return ToolResult(data=ra.grid_review_summary(scope="scanned"))


def _list_grid_sections(tool_input: dict) -> ToolResult:
    """Return matching review cells with a bounded preview of their shapes."""
    import review_api as ra

    fc = ra.grid_review_sections(scope="scanned")
    status_filter = tool_input.get("status")

    def _cell_id(f: dict) -> str | None:
        props = f.get("properties") or {}
        cid = props.get("id") if props.get("id") is not None else props.get("cell_id")
        return str(cid) if cid is not None else None

    if status_filter:
        feats = [
            f
            for f in fc.get("features", [])
            if (f.get("properties") or {}).get("status") == status_filter
        ]
        return ToolResult(
            data={
                "count": len(feats),
                "cell_ids": [_cell_id(f) for f in feats],
            }
        )
    return ToolResult(data={"count": fc.get("count", 0), "features": fc.get("features", [])[:50]})


def _grid_next() -> ToolResult:
    """Find the next pending scanned cell for the reviewer."""
    import review_api as ra

    return ToolResult(data=ra.grid_review_next(scope="scanned"))


def _estimate_erase(tool_input: dict, ctx: AgentMapContext) -> ToolResult:
    """Count active buildings in the target bounds before proposing an erase operation."""
    center, radius_m = _resolve_erase_params(tool_input, ctx)
    if not center:
        return ToolResult(ok=False, error="center [lat, lng] and radius_m required")
    con = scan_store.connect()
    try:
        feats = scan_store.query_detections(con, None, tuple(_circle_bbox(center, radius_m)))
    finally:
        con.close()
    active = [f for f in feats if (f.get("properties") or {}).get("status") in ("pending", "confirmed", None)]
    return ToolResult(data={"count": len(active)})


def _erase_circle(tool_input: dict, ctx: AgentMapContext) -> ToolResult:
    """Reject buildings in the selected area and record the agent as the actor."""
    center, radius_m = _resolve_erase_params(tool_input, ctx)
    if not center:
        return ToolResult(ok=False, error="center and radius_m required")
    api_security.check_erase_radius(radius_m)
    con = scan_store.connect()
    try:
        result = scan_store.erase_in_circle(
            con, (center[0], center[1]), radius_m, actor=AGENT_ACTOR
        )
    finally:
        con.close()
    return ToolResult(data=result)


def _resolve_erase_params(tool_input: dict, ctx: AgentMapContext) -> tuple[list[float], float] | tuple[None, None]:
    """Choose the explicitly requested erase area or the square currently on the map."""
    center = tool_input.get("center")
    radius_m = tool_input.get("radius_m")
    if center and len(center) == 2 and radius_m:
        return center, float(radius_m)
    resolved = _resolve_square_from_context(ctx)
    if resolved:
        _, c, r = resolved
        return c, r
    return None, None


def _batch_status(tool_input: dict, status: str) -> ToolResult:
    # ids were resolved (call args or map selection) before any confirmation, so
    # a confirmed action replays against the same rows the summary counted.
    """Apply a decision to the exact building IDs already resolved before any confirmation."""
    ids = tool_input.get("ids") or []
    api_security.check_batch_ids(ids)
    if not ids:
        return ToolResult(ok=False, error="no detection ids given")
    con = scan_store.connect()
    try:
        n = scan_store.set_status_batch(con, ids, status, actor=AGENT_ACTOR)
    finally:
        con.close()
    return ToolResult(data={"updated": n, "status": status})


def _merge(tool_input: dict) -> ToolResult:
    """Combine selected building outlines using the shared persistence and audit rules."""
    ids = tool_input.get("ids") or []
    api_security.check_batch_ids(ids)
    if len(ids) < 2:
        return ToolResult(ok=False, error="merge requires at least two ids")
    con = scan_store.connect()
    try:
        result = scan_store.merge_detections(con, ids, actor=AGENT_ACTOR)
    finally:
        con.close()
    return ToolResult(data=result)


def _complete_grid(tool_input: dict) -> ToolResult:
    """Record the selected cell as reviewed by the agent, keeping its actor information."""
    import review_api as ra

    cell_id = tool_input.get("cell_id")
    if not cell_id:
        return ToolResult(ok=False, error="cell_id required")
    return ToolResult(data=ra.grid_review_complete(cell_id, scope="scanned", actor=AGENT_ACTOR))


def _reopen_grid(tool_input: dict) -> ToolResult:
    """Return a selected review cell to pending so it can be inspected again."""
    import review_api as ra

    cell_id = tool_input.get("cell_id")
    if not cell_id:
        return ToolResult(ok=False, error="cell_id required")
    return ToolResult(data=ra.grid_review_reopen(cell_id, scope="scanned"))


def _visible_scan_actions(
    center: list[float],
    radius_m: float,
    *,
    model: str = "sam3",
) -> list[dict]:
    """Client steps so the user sees the same scan UI as clicking Scan manually."""
    lat, lng = float(center[0]), float(center[1])
    return [
        {"action": "switch_to_scan_tab", "params": {}},
        {"action": "toggle_layer", "params": {"layer": "scan", "visible": True}},
        {"action": "toggle_layer", "params": {"layer": "confirmed", "visible": True}},
        {"action": "fly_to", "params": {"lat": lat, "lng": lng}},
        {"action": "set_map_tool", "params": {"tool": "single"}},
        {"action": "set_scan_square", "params": {"center": [lat, lng], "radius_m": radius_m}},
        {"action": "run_scan", "params": {"center": [lat, lng], "radius_m": radius_m, "model": model}},
    ]


def _resolve_scan_params(
    tool_input: dict,
    ctx: AgentMapContext,
) -> tuple[list[float], float, list[float], list[float]] | None:
    """Return (center, radius_m, bbox, center) or None if params missing."""
    bbox = tool_input.get("bbox")
    center = tool_input.get("center")
    radius_m = tool_input.get("radius_m")
    if not bbox:
        if center and len(center) == 2 and radius_m:
            radius_m = float(radius_m)
            center = [float(center[0]), float(center[1])]
            bbox = _circle_bbox(center, radius_m)
        else:
            resolved = _resolve_square_from_context(ctx)
            if not resolved:
                return None
            bbox, center, radius_m = resolved
    elif center and len(center) == 2:
        center = [float(center[0]), float(center[1])]
        radius_m = float(radius_m or ctx.scanRadiusM or 250)
    else:
        return None
    return center, float(radius_m), bbox, center


def _scan_area(
    tool_input: dict,
    ctx: AgentMapContext,
    on_progress: ProgressCallback | None,
) -> ToolResult:
    """Prepare visible browser scan steps; the browser performs the scan and reports its result."""
    resolved = _resolve_scan_params(tool_input, ctx)
    if not resolved:
        return ToolResult(
            ok=False,
            error="No scan square placed — set_scan_square or provide center + radius_m",
        )
    center, radius_m, _bbox, _ = resolved
    model = tool_input.get("model") or "sam3"
    if on_progress:
        on_progress("scan_area", "ui", {"center": center, "radius_m": radius_m})
    return ToolResult(
        deferred_client=True,
        client_actions=_visible_scan_actions(center, radius_m, model=model),
        data={
            "status": "running_on_map",
            "center": center,
            "radius_m": radius_m,
            "model": model,
        },
    )


def _scan_multiple(
    tool_input: dict,
    ctx: AgentMapContext,
    on_progress: ProgressCallback | None,
) -> ToolResult:
    """Validate planned squares and return a sequence of visible browser scan actions."""
    squares = tool_input.get("squares") or ctx.plannedSquares
    if not squares:
        resolved = _resolve_square_from_context(ctx)
        if resolved:
            _, c, r = resolved
            squares = [{"center": c, "radius_m": r}]
    if not squares:
        return ToolResult(ok=False, error="No squares to scan")
    if len(squares) > 24:
        return ToolResult(ok=False, error="At most 24 squares per batch")

    normalized: list[dict] = []
    for sq in squares:
        center = sq.get("center")
        if not center or len(center) != 2:
            continue
        radius_m = float(sq.get("radius_m") or sq.get("radiusM") or ctx.scanRadiusM)
        normalized.append({"center": [float(center[0]), float(center[1])], "radius_m": radius_m})
    if not normalized:
        return ToolResult(ok=False, error="No valid squares to scan")

    first = normalized[0]["center"]
    actions: list[dict] = [
        {"action": "switch_to_scan_tab", "params": {}},
        {"action": "toggle_layer", "params": {"layer": "scan", "visible": True}},
        {"action": "toggle_layer", "params": {"layer": "confirmed", "visible": True}},
        {"action": "fly_to", "params": {"lat": first[0], "lng": first[1]}},
        {"action": "set_map_tool", "params": {"tool": "multi"}},
        {"action": "add_planned_squares", "params": {"squares": normalized}},
        {"action": "run_scan_multiple", "params": {"squares": normalized, "model": "sam3"}},
    ]
    if on_progress:
        on_progress("scan_multiple_squares", "ui", {"count": len(normalized)})
    return ToolResult(
        deferred_client=True,
        client_actions=actions,
        data={"status": "running_on_map", "squares": len(normalized)},
    )


_PLACE_LOOKUP = {
    "ann_arbor": {
        "ann arbor": [42.2808, -83.7430],
        "central campus": [42.2768, -83.7382],
        "campus": [42.2768, -83.7382],
        "downtown": [42.2809, -83.7485],
        "old west side": [42.2770, -83.7552],
    },
}


def _viewport_center_radius(ctx: AgentMapContext) -> tuple[list[float], float] | None:
    """Choose a bounded scan square from the current visible map extent."""
    bbox = ctx.viewportBbox
    if not bbox or len(bbox) != 4:
        return None
    west, south, east, north = bbox
    lat = (south + north) / 2
    lng = (west + east) / 2
    lat_span = (north - south) * 111320.0 / 2
    lng_span = (east - west) * 111320.0 * math.cos(math.radians(lat)) / 2
    radius_m = min(max(lat_span, lng_span), 500.0)
    return [lat, lng], max(radius_m, 50.0)


def _scan_viewport(
    tool_input: dict,
    ctx: AgentMapContext,
    on_progress: ProgressCallback | None,
) -> ToolResult:
    """Request a visible scan of the map view using the same guarded single-scan workflow."""
    resolved = _viewport_center_radius(ctx)
    if not resolved:
        return ToolResult(ok=False, error="No map viewport — pan/zoom the map first")
    center, radius_m = resolved
    if tool_input.get("radius_m"):
        radius_m = float(tool_input["radius_m"])
    model = tool_input.get("model") or "sam3"
    merged = {"center": center, "radius_m": radius_m, "model": model}
    return _scan_area(merged, ctx, on_progress)


def _get_pending_summary(tool_input: dict) -> ToolResult:
    """Read a limited set of pending buildings plus the total without loading all their geometry."""
    limit = max(1, min(int(tool_input.get("limit", 1)), 10))
    con = scan_store.connect()
    try:
        total = scan_store.count_detections(con, "pending", None)
        head = scan_store.top_pending(con, limit)
    finally:
        con.close()
    return ToolResult(data={"count": total, "next": head})


def _review_next_pending(tool_input: dict, ctx: AgentMapContext) -> ToolResult:
    """Choose the next pending building and return a browser focus action."""
    summary = _get_pending_summary({"limit": 1})
    nxt = (summary.data.get("next") or [])
    if not nxt:
        return ToolResult(data={"status": "empty", "message": "No pending detections in queue"})
    det = nxt[0]
    det_id = det.get("id")
    if not det_id:
        return ToolResult(ok=False, error="Could not resolve next pending detection")
    actions = [
        {"action": "switch_to_review_tab", "params": {}},
        {"action": "focus_detection", "params": {"id": det_id}},
    ]
    if det.get("lat") is not None and det.get("lng") is not None:
        actions.insert(1, {"action": "fly_to", "params": {"lat": det["lat"], "lng": det["lng"]}})
    return ToolResult(client_actions=actions, data={"focused_id": det_id, "detection": det})


def _resolve_place(tool_input: dict, ctx: AgentMapContext) -> ToolResult:
    """Look up a supported place within the current study area; do not guess unknown coordinates."""
    name = (tool_input.get("name") or tool_input.get("place") or "").strip().lower()
    if not name:
        return ToolResult(ok=False, error="place name required")
    area = ctx.areaSlug or "ann_arbor"
    places = _PLACE_LOOKUP.get(area, {})
    key = name.replace(" ", "_").replace("-", "_")
    coords = places.get(key)
    if not coords:
        for pk, pv in places.items():
            if key in pk or pk in key:
                coords = pv
                break
    if not coords:
        return ToolResult(ok=False, error=f"Unknown place {name!r} for area {area}")
    return ToolResult(data={"place": name, "center": coords, "area": area})


def _focus_ai_flag(tool_input: dict) -> ToolResult:
    """Find a requested advisory building flag and focus the matching footprint."""
    import review_api as ra

    verdict = tool_input.get("verdict")
    index = int(tool_input.get("index", 0))
    data = ra.ai_building_checks(verdict)
    feats = data.get("features") or []
    if not feats:
        return ToolResult(data={"status": "empty", "message": "No flagged footprints found"})
    if index < 0 or index >= len(feats):
        return ToolResult(ok=False, error=f"index out of range (0-{len(feats) - 1})")
    feat = feats[index]
    props = feat.get("properties") or {}
    det_id = props.get("id")
    lat = props.get("lat")
    lng = props.get("lng")
    actions: list[dict] = [{"action": "switch_to_review_tab", "params": {}}]
    if lat is not None and lng is not None:
        actions.append({"action": "fly_to", "params": {"lat": lat, "lng": lng}})
    if det_id:
        actions.append({"action": "focus_detection", "params": {"id": det_id}})
    return ToolResult(
        client_actions=actions,
        data={"index": index, "total": len(feats), "detection_id": det_id, "verdict": props.get("verdict")},
    )


def _job_status(tool_input: dict) -> ToolResult:
    """Look up a queued scan or paint job by its temporary ticket."""
    import job_queue

    job_id = tool_input.get("job_id")
    if not job_id:
        return ToolResult(ok=False, error="job_id required")
    job = job_queue.get(job_id)
    if job is None:
        return ToolResult(ok=False, error="unknown or expired job")
    return ToolResult(data=job.public())


def _list_jobs(tool_input: dict) -> ToolResult:
    """Return recent background jobs with a bounded result list."""
    import job_queue

    limit = int(tool_input.get("limit", 10))
    jobs = job_queue.list_jobs(max(1, min(limit, 25)))
    return ToolResult(data={"jobs": [j.public(include_result=False) for j in jobs]})


def _ai_flags(tool_input: dict) -> ToolResult:
    """Read optional building-check advice without treating it as a human approval."""
    import review_api as ra

    verdict = tool_input.get("verdict")
    return ToolResult(data=ra.ai_building_checks(verdict))


def _ai_duplicates(tool_input: dict) -> ToolResult:
    """Read optional suspected-duplicate advice for later inspection."""
    import review_api as ra

    verdict = tool_input.get("verdict")
    return ToolResult(data=ra.ai_duplicate_checks(verdict))
