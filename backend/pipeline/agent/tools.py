"""Anthropic tool schemas and classification for the Ann Arbor Footprints agent."""

from __future__ import annotations

# Tools executed on the server (DB / job queue / existing review logic).
SERVER_TOOLS = frozenset(
    {
        "get_detection_stats",
        "get_coverage",
        "get_coverage_remaining",
        "count_detections_in_bbox",
        "get_grid_summary",
        "list_grid_sections",
        "get_next_pending_grid_cell",
        "list_cells_with_buildings",
        "get_job_status",
        "list_recent_jobs",
        "get_ai_building_flags",
        "get_ai_duplicate_pairs",
        "scan_area",
        "scan_multiple_squares",
        "scan_viewport",
        "get_pending_summary",
        "review_next_pending",
        "resolve_place",
        "focus_ai_flag",
        "erase_in_circle",
        "erase_detections",
        "confirm_detections",
        "merge_detections",
        "complete_grid_cell",
        "reopen_grid_cell",
        "estimate_erase_in_circle",
    }
)

# Tools that emit client_action for the browser to execute.
CLIENT_TOOLS = frozenset(
    {
        "set_scan_square",
        "add_scan_squares",
        "fly_to",
        "focus_detection",
        "select_grid_cell",
        "enable_grid_review_mode",
        "set_map_tool",
        "toggle_layer",
    }
)

DESTRUCTIVE_TOOLS = frozenset(
    {
        "erase_in_circle",
        "erase_detections",
        "scan_multiple_squares",
    }
)

TOOL_DEFINITIONS: list[dict] = [
    {
        "name": "get_detection_stats",
        "description": "Get pending/confirmed/rejected counts and percent scanned.",
        "input_schema": {
            "type": "object",
            "properties": {"light": {"type": "boolean", "default": True}},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_coverage",
        "description": "Get scanned area union and percent of city covered.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_coverage_remaining",
        "description": "Get unscanned (remaining) area summary.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "count_detections_in_bbox",
        "description": "Count detections in a bbox, optionally filtered by status.",
        "input_schema": {
            "type": "object",
            "properties": {
                "bbox": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "[west, south, east, north]",
                },
                "status": {
                    "type": "string",
                    "enum": ["pending", "confirmed", "rejected"],
                },
            },
            "required": ["bbox"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_grid_summary",
        "description": "Grid review progress: complete vs pending cell counts.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_grid_sections",
        "description": "List land grid cells with optional status filter.",
        "input_schema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["pending", "complete"]},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_next_pending_grid_cell",
        "description": "Next unreviewed grid cell id, center, and bbox.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "scan_area",
        "description": "Run a CV scan visibly on the map: flies to location, places scan square, runs SAM 3 like the Scan button. Provide center [lat,lng] and radius_m, or use map context.",
        "input_schema": {
            "type": "object",
            "properties": {
                "bbox": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "[west, south, east, north]. Omit to use current scan square from context.",
                },
                "center": {"type": "array", "items": {"type": "number"}},
                "radius_m": {"type": "number"},
                "model": {"type": "string", "default": "sam3"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "scan_viewport",
        "description": "Scan the area currently visible on the map (uses viewport bbox from context). Optional radius_m override.",
        "input_schema": {
            "type": "object",
            "properties": {
                "radius_m": {"type": "number"},
                "model": {"type": "string", "default": "sam3"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_pending_summary",
        "description": "Summarize pending review queue — count and next detection(s) by confidence.",
        "input_schema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 1, "minimum": 1, "maximum": 10}},
            "additionalProperties": False,
        },
    },
    {
        "name": "review_next_pending",
        "description": "Fly to and focus the highest-confidence pending detection for human review.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "resolve_place",
        "description": "Resolve a place name to lat/lng within the current area (e.g. downtown, campus).",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Place name to look up"},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "focus_ai_flag",
        "description": "Fly to a flagged footprint by its position in the results. Default index 0.",
        "input_schema": {
            "type": "object",
            "properties": {
                "index": {"type": "integer", "default": 0},
                "verdict": {"type": "string", "enum": ["building", "not_building", "uncertain"]},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "scan_multiple_squares",
        "description": "Scan several squares sequentially on the map UI (multi-square mode). Shows each square and runs like manual multi-scan.",
        "input_schema": {
            "type": "object",
            "properties": {
                "squares": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "center": {"type": "array", "items": {"type": "number"}},
                            "radius_m": {"type": "number"},
                        },
                        "required": ["center", "radius_m"],
                    },
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "estimate_erase_in_circle",
        "description": "Count detections that would be erased in a circle (preflight before erase).",
        "input_schema": {
            "type": "object",
            "properties": {
                "center": {"type": "array", "items": {"type": "number"}},
                "radius_m": {"type": "number"},
            },
            "required": ["center", "radius_m"],
            "additionalProperties": False,
        },
    },
    {
        "name": "erase_in_circle",
        "description": "Reject all pending/confirmed detections whose centroid falls in a circle.",
        "input_schema": {
            "type": "object",
            "properties": {
                "center": {"type": "array", "items": {"type": "number"}},
                "radius_m": {"type": "number"},
            },
            "required": ["center", "radius_m"],
            "additionalProperties": False,
        },
    },
    {
        "name": "erase_detections",
        "description": "Reject specific detection ids.",
        "input_schema": {
            "type": "object",
            "properties": {
                "ids": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["ids"],
            "additionalProperties": False,
        },
    },
    {
        "name": "confirm_detections",
        "description": "Confirm specific detection ids as real buildings.",
        "input_schema": {
            "type": "object",
            "properties": {
                "ids": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["ids"],
            "additionalProperties": False,
        },
    },
    {
        "name": "merge_detections",
        "description": "Merge overlapping detections into one polygon.",
        "input_schema": {
            "type": "object",
            "properties": {
                "ids": {"type": "array", "items": {"type": "integer"}, "minItems": 2},
            },
            "required": ["ids"],
            "additionalProperties": False,
        },
    },
    {
        "name": "complete_grid_cell",
        "description": "Mark a grid review cell as complete.",
        "input_schema": {
            "type": "object",
            "properties": {"cell_id": {"type": "string"}},
            "required": ["cell_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "fly_to",
        "description": "Pan the map camera to a lat/lng.",
        "input_schema": {
            "type": "object",
            "properties": {
                "lat": {"type": "number"},
                "lng": {"type": "number"},
            },
            "required": ["lat", "lng"],
            "additionalProperties": False,
        },
    },
    {
        "name": "set_scan_square",
        "description": "Place the scan square at a lat/lng with optional radius in meters.",
        "input_schema": {
            "type": "object",
            "properties": {
                "center": {"type": "array", "items": {"type": "number"}},
                "radius_m": {"type": "number"},
            },
            "required": ["center"],
            "additionalProperties": False,
        },
    },
    {
        "name": "focus_detection",
        "description": "Focus the review queue on a detection id.",
        "input_schema": {
            "type": "object",
            "properties": {"detection_id": {"type": "integer"}},
            "required": ["detection_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "enable_grid_review_mode",
        "description": "Turn grid review overlay on or off.",
        "input_schema": {
            "type": "object",
            "properties": {"enabled": {"type": "boolean"}},
            "required": ["enabled"],
            "additionalProperties": False,
        },
    },
]
