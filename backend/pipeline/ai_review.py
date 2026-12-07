"""Classify an outlined image crop for optional footprint review.

Single crops can be flagged as possible false detections. Paired outlines
can be flagged as possible duplicates. The caller stores the suggestions
for a reviewer to inspect."""
from __future__ import annotations

import base64
import json
import os

import requests
from pyproj import Transformer
from shapely.geometry import shape
from shapely.ops import transform as shp_transform

import config

# Model split by task shape/volume: the building check runs ~7,000 times, so it
# uses Sonnet (strong at simple image classification, ~5x cheaper); the duplicate
# check runs ~90 times on subtler roofline judgment, so it can afford Fable.
# The shared model setting applies unless a task has its own override.
_DEFAULT = os.environ.get("AI_REVIEW_MODEL")
TRIAGE_MODEL = os.environ.get("AI_TRIAGE_MODEL") or _DEFAULT or "claude-sonnet-5"
DEDUP_MODEL = os.environ.get("AI_DEDUP_MODEL") or _DEFAULT or "claude-fable-5"

_to_metric = Transformer.from_crs(config.WGS84, config.METRIC_CRS, always_xy=True).transform
_to_wgs84 = Transformer.from_crs(config.METRIC_CRS, config.WGS84, always_xy=True).transform

CROP_PX = config.MIN_CROP_PX
MIN_PAD_M = 12.0  # minimum padding around the smallest geometries
PAD_FRACTION = 0.6  # padding as a fraction of the geometry's own bounding size
# Esri's export endpoint returns HTTP 500 on very small extents (the review API's
# live-scan code hit the same wall). 160m across at 480px is 0.33 m/px — enough
# to keep single-house crops working while staying above the failure threshold.
MIN_EXTENT_M = 160.0

BUILDING_CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {
            "type": "string",
            "enum": ["building", "not_building", "uncertain"],
        },
        "reasoning": {
            "type": "string",
            "description": "One or two sentences explaining the verdict.",
        },
    },
    "required": ["verdict", "reasoning"],
    "additionalProperties": False,
}

DUPLICATE_CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {
            "type": "string",
            "enum": ["same_building", "different_buildings", "uncertain"],
        },
        "reasoning": {
            "type": "string",
            "description": "One or two sentences explaining the verdict.",
        },
    },
    "required": ["verdict", "reasoning"],
    "additionalProperties": False,
}

BUILDING_CHECK_SYSTEM = """\
You are assisting a human reviewer doing quality control on a computer-vision \
building-footprint dataset for Ann Arbor, Michigan. A model \
proposed this outline as a building and a human already confirmed it, but \
confirmations can still be wrong, so you're a second check.

Common false positives here: parked vehicles, shadows, sports courts, \
solar panel arrays, swimming pools, construction sites, and tree canopy or \
bare pavement that got segmented as if it were a roof. Roofs may be asphalt \
shingle, flat commercial, or metal, and can be small (under 30 m²) — small \
size alone is not a reason to reject.

You'll be shown one satellite image crop with a red outline marking the \
detection. Decide:
- "building" — a real structure with a roof (house, garage, shed, barn, \
  commercial building, etc.)
- "not_building" — clearly something else (see the list above, or bare \
  ground/vegetation/water)
- "uncertain" — genuinely ambiguous even for a careful human (heavy tree \
  cover, poor image quality, or a structure type you can't confidently \
  classify)

Be conservative: only say "not_building" when you're fairly confident. This \
is a triage signal for a human, not a final deletion — false "not_building" \
verdicts waste reviewer time re-confirming real buildings, but that's much \
cheaper than a real building silently vanishing from a research sampling frame."""

DUPLICATE_CHECK_SYSTEM = """\
You are assisting a human reviewer doing quality control on a computer-vision \
building-footprint dataset for Ann Arbor. Two separate detection \
records sit close together on the map. You'll be shown one satellite image \
crop with TWO outlines: one in red, one in blue.

Decide whether the red and blue outlines are:
- "same_building" — they're two overlapping/split masks of the SAME physical \
  roof (the model or a human accidentally created two records for one \
  building)
- "different_buildings" — they're two genuinely separate structures close \
  together (a house and a detached garage, or two neighboring buildings — \
  common in Ann Arbor neighborhoods)
- "uncertain" — you can't tell confidently (e.g. one outline barely visible, \
  ambiguous roof lines)

Look at rooflines, shadows, and separation gaps, not just how close the \
outlines are — adjacent buildings on the same lot are common and are NOT \
duplicates."""


def client():
    """Open the image-review client using the configured provider key."""
    import anthropic  # local import: keep this an optional dependency for callers

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. Add it to the repo-root .env and make"
            " sure your shell has sourced it (scripts/lib/load_env.sh), or export it"
            " directly before running this script."
        )
    return anthropic.Anthropic()


def _padded_bbox_wgs84(geoms_wgs84: list) -> tuple[float, float, float, float]:
    """Bounding box around one or more WGS84 geometries, padded for context.

    Why: A crop tight to the geometry itself gives the model no surrounding
    context (driveway, shadow, neighboring structures) to judge shape/texture.
    Returns: (west, south, east, north) in degrees.
    """
    geoms_m = [shp_transform(_to_metric, g) for g in geoms_wgs84]
    xs_min = min(g.bounds[0] for g in geoms_m)
    ys_min = min(g.bounds[1] for g in geoms_m)
    xs_max = max(g.bounds[2] for g in geoms_m)
    ys_max = max(g.bounds[3] for g in geoms_m)
    w, h = xs_max - xs_min, ys_max - ys_min
    pad = max(MIN_PAD_M, PAD_FRACTION * max(w, h))
    from shapely.geometry import box as _box

    x0, y0, x1, y1 = xs_min - pad, ys_min - pad, xs_max + pad, ys_max + pad
    # Grow to the minimum extent Esri will serve, keeping the crop centered.
    if (x1 - x0) < MIN_EXTENT_M:
        cx = (x0 + x1) / 2
        x0, x1 = cx - MIN_EXTENT_M / 2, cx + MIN_EXTENT_M / 2
    if (y1 - y0) < MIN_EXTENT_M:
        cy = (y0 + y1) / 2
        y0, y1 = cy - MIN_EXTENT_M / 2, cy + MIN_EXTENT_M / 2
    padded_m = _box(x0, y0, x1, y1)
    padded_wgs = shp_transform(_to_wgs84, padded_m)
    return padded_wgs.bounds  # (minx, miny, maxx, maxy) == (west, south, east, north)


def _fetch_crop(bbox: tuple[float, float, float, float]) -> bytes:
    """Download a georeferenced JPEG crop for `bbox` at a fixed CROP_PX size."""
    west, south, east, north = bbox
    r = requests.get(
        config.SCAN_IMAGERY_URL,
        params={
            "bbox": f"{west},{south},{east},{north}",
            "bboxSR": "4326",
            "imageSR": "4326",
            "size": f"{CROP_PX},{CROP_PX}",
            "format": "jpg",
            "f": "image",
        },
        timeout=60,
    )
    r.raise_for_status()
    return r.content


def _draw_outline(img_bytes: bytes, bbox, rings: list[tuple[list, str]]) -> bytes:
    """Draw polygon outlines on the crop to show exactly
    which shape(s) are being asked about (multiple close buildings can appear
    in frame otherwise).

    Inputs: `rings` — list of (list of [lng, lat] coords, hex color) pairs.
    Returns: JPEG bytes with outlines drawn.
    """
    from io import BytesIO

    from PIL import Image, ImageDraw

    west, south, east, north = bbox
    img = Image.open(BytesIO(img_bytes)).convert("RGB")
    draw = ImageDraw.Draw(img)
    w, h = img.size

    def to_px(lng, lat):
        x = (lng - west) / (east - west) * w
        y = (north - lat) / (north - south) * h  # image y grows downward
        return (x, y)

    for coords, color in rings:
        pts = [to_px(lng, lat) for lng, lat in coords]
        draw.line(pts + [pts[0]], fill=color, width=3)

    out = BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()


def _ask(client, model: str, system: str, schema: dict, image_bytes: bytes) -> dict:
    """One vision classification call. Returns the parsed {verdict, reasoning} dict."""
    b64 = base64.b64encode(image_bytes).decode("ascii")
    resp = client.messages.create(
        model=model,
        max_tokens=1024,
        system=system,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/jpeg", "data": b64},
                    },
                    {"type": "text", "text": "Classify this."},
                ],
            }
        ],
        output_config={"format": {"type": "json_schema", "schema": schema}},
    )
    if resp.stop_reason == "refusal":
        return {"verdict": "uncertain", "reasoning": "model declined to classify"}
    text = "".join(b.text for b in resp.content if b.type == "text")
    return json.loads(text)


def _outline_rings(geom) -> list[list]:
    """Exterior rings for a polygon or every part of a multi-part footprint.

    A clipped roof can be a MultiPolygon. Reading ``.exterior`` on that type
    raises, so the QA image never gets drawn and the check is recorded as an error.
    """
    kind = getattr(geom, "geom_type", None)
    if kind == "Polygon":
        return [list(geom.exterior.coords)]
    if kind == "MultiPolygon":
        return [list(part.exterior.coords) for part in geom.geoms if not part.is_empty]
    if kind == "GeometryCollection":
        rings: list[list] = []
        for part in geom.geoms:
            rings.extend(_outline_rings(part))
        return rings
    return []


def classify_building(client, geometry_geojson: dict, model: str = None) -> dict:
    """Ask the image model whether one detection's geometry looks like a real building.

    Inputs: `client` — anthropic.Anthropic instance; `geometry_geojson` — the
    detection's GeoJSON polygon (WGS84); `model` — override (default TRIAGE_MODEL).
    Returns: {"verdict": "building"|"not_building"|"uncertain", "reasoning": str}
    Side effects: One Esri HTTP fetch + one Anthropic API call.
    """
    geom = shape(geometry_geojson)
    bbox = _padded_bbox_wgs84([geom])
    img = _fetch_crop(bbox)
    rings = [(ring, "red") for ring in _outline_rings(geom)]
    if rings:
        img = _draw_outline(img, bbox, rings)
    return _ask(client, model or TRIAGE_MODEL, BUILDING_CHECK_SYSTEM, BUILDING_CHECK_SCHEMA, img)


def classify_duplicate_pair(client, geometry_a: dict, geometry_b: dict, model: str = None) -> dict:
    """Ask the image model whether two nearby detections are the same building or two
    separate structures.

    Returns: {"verdict": "same_building"|"different_buildings"|"uncertain", "reasoning": str}
    Side effects: One Esri HTTP fetch + one Anthropic API call.
    """
    geom_a, geom_b = shape(geometry_a), shape(geometry_b)
    bbox = _padded_bbox_wgs84([geom_a, geom_b])
    img = _fetch_crop(bbox)
    rings = [(ring, "red") for ring in _outline_rings(geom_a)]
    rings += [(ring, "#3388ff") for ring in _outline_rings(geom_b)]
    if rings:
        img = _draw_outline(img, bbox, rings)
    return _ask(client, model or DEDUP_MODEL, DUPLICATE_CHECK_SYSTEM, DUPLICATE_CHECK_SCHEMA, img)
