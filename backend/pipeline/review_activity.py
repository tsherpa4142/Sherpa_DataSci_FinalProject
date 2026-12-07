"""Read shared building history and latest review marks without changing data.

Building events are append-only. Section/community/pin rows retain only their
latest saved state; expose that distinction rather than inventing audit history.
Reviewer filtering happens before pagination, so a busy reviewer cannot hide
another person's older work behind the first page.
"""
from __future__ import annotations

from datetime import datetime

import psycopg


_ACTIVITY = """
    SELECT 'building:' || id::text AS id, 'building' AS kind,
           detection_id::text AS subject_id, action, from_status, to_status,
           reason, COALESCE(NULLIF(BTRIM(actor), ''), 'unknown') AS actor,
           created_at, 'history' AS record_type
    FROM detection_event
    UNION ALL
    SELECT 'section:' || cell_id, 'section', cell_id,
           CASE WHEN status = 'pending' THEN 'section_pending'
                WHEN reviewer IN ('codex', 'agent') THEN 'section_ai_reviewed'
                ELSE 'section_complete' END,
           NULL, status, NULL,
           COALESCE(NULLIF(BTRIM(reviewer), ''), 'unknown'),
           COALESCE(updated_at, completed_at), 'latest'
    FROM grid_review_section
    UNION ALL
    SELECT 'community_flag:' || cell_id, 'section', cell_id,
           'community_flagged', NULL, 'flagged', NULL,
           COALESCE(NULLIF(BTRIM(flagged_by), ''), 'unknown'), flagged_at, 'latest'
    FROM grid_community_review WHERE flagged_at IS NOT NULL
    UNION ALL
    SELECT 'community_review:' || cell_id, 'section', cell_id,
           'community_reviewed', NULL, 'reviewed', NULL,
           COALESCE(NULLIF(BTRIM(reviewed_by), ''), 'unknown'), reviewed_at, 'latest'
    FROM grid_community_review WHERE status = 'reviewed' AND reviewed_at IS NOT NULL
    UNION ALL
    SELECT 'paint_pin:' || id::text, 'paint_pin', id::text,
           'paint_later_' || status, NULL, status, error, 'unknown',
           COALESCE(updated_at, created_at), 'latest'
    FROM paint_later_point
"""


def read_activity(
    con: psycopg.Connection,
    *,
    limit: int = 50,
    actor: str | None = None,
    actors: list[str] | None = None,
    before_time: datetime | None = None,
    before_key: str | None = None,
) -> dict:
    """Return a bounded page and reviewer choices from the current area's schema."""
    filters = ["created_at IS NOT NULL"]
    params: list = []
    if actor:
        filters.append("actor = %s")
        params.append(actor)
    if actors:
        filters.append("actor = ANY(%s)")
        params.append(actors)
    if before_time is not None and before_key is not None:
        filters.append("(created_at, id) < (%s, %s)")
        params.extend([before_time, before_key])
    params.append(limit + 1)
    rows = con.execute(
        f"SELECT * FROM ({_ACTIVITY}) AS activity WHERE "
        + " AND ".join(filters)
        + " ORDER BY created_at DESC, id DESC LIMIT %s",
        params,
    ).fetchall()
    # Options cover all recorded reviewers, not just the current page/filter.
    reviewers = con.execute(
        f"SELECT DISTINCT actor FROM ({_ACTIVITY}) AS activity"
        " WHERE created_at IS NOT NULL ORDER BY actor"
    ).fetchall()
    events = []
    for row in rows[:limit]:
        item = dict(row)
        item["created_at"] = row["created_at"].isoformat()
        events.append(item)
    next_cursor = None
    if len(rows) > limit and events:
        next_cursor = {"time": events[-1]["created_at"], "key": events[-1]["id"]}
    return {
        "events": events,
        "reviewers": [row["actor"] for row in reviewers],
        "next_cursor": next_cursor,
    }
