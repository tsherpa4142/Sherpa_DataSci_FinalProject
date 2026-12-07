"""Build row-and-column review grids for the map.

Map review cells use r{row}c{col} identifiers. The city's metric scan grid
is generated separately in city_geometry.scan_cells."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

# Ann Arbor WGS84 bbox — keep in sync with config.STUDY_BBOX / city_geometry
from config import STUDY_BBOX
DEFAULT_CELL_M = 500.0
DEFAULT_OVERLAP = 0.15  # batch scan only — review mode uses overlap=0
_CELL_ID_RE = re.compile(r"^r(\d+)c(\d+)$")


def cell_sort_key(cell_id: str) -> tuple[int, int, str]:
    """Numeric (row, col) key so r2 sorts before r10 (lexicographic string sort does not)."""
    m = _CELL_ID_RE.match(cell_id)
    if m:
        return (int(m.group(1)), int(m.group(2)), cell_id)
    return (10**9, 10**9, cell_id)


def _grid_steps(
    aoi: tuple[float, float, float, float],
    cell_m: float,
    overlap: float,
) -> tuple[float, float, float, float, float, float]:
    """Return (west, south, dlat_cell, dlat_step, dlng_cell, dlng_step) for ``build_grid``."""
    west, south, east, north = aoi
    midlat = (south + north) / 2.0
    m_per_deg_lat = 111_320.0
    m_per_deg_lng = 111_320.0 * math.cos(math.radians(midlat))
    step_m = cell_m * (1.0 - overlap)
    dlat_cell, dlat_step = cell_m / m_per_deg_lat, step_m / m_per_deg_lat
    dlng_cell, dlng_step = cell_m / m_per_deg_lng, step_m / m_per_deg_lng
    return west, south, dlat_cell, dlat_step, dlng_cell, dlng_step


def cell_id_at(
    lng: float,
    lat: float,
    aoi: tuple[float, float, float, float] = STUDY_BBOX,
    cell_m: float = DEFAULT_CELL_M,
    overlap: float = DEFAULT_OVERLAP,
) -> str | None:
    """Stable ``r{row}c{col}`` for a WGS84 point, or ``None`` if outside the AOI.

    Matches ``build_grid`` indexing (half-open steps; east/north edge clipped cells
    still use the same row/col as the unclipped origin).
    """
    west, south, east, north = aoi
    if lng < west or lng > east or lat < south or lat > north:
        return None
    _w, _s, _dlat_cell, dlat_step, _dlng_cell, dlng_step = _grid_steps(aoi, cell_m, overlap)
    if dlat_step <= 0 or dlng_step <= 0:
        return None
    # Points exactly on the north/east AOI edge belong to the last row/col
    # (same inclusive edge behavior as the nested membership loop).
    row = int((lat - south) / dlat_step)
    col = int((lng - west) / dlng_step)
    # Clamp floating-point edge cases just outside the last step.
    max_row = max(0, math.ceil((north - south) / dlat_step) - 1)
    max_col = max(0, math.ceil((east - west) / dlng_step) - 1)
    row = min(max(row, 0), max_row)
    col = min(max(col, 0), max_col)
    return f"r{row}c{col}"


def build_grid(
    aoi: tuple[float, float, float, float] = STUDY_BBOX,
    cell_m: float = DEFAULT_CELL_M,
    overlap: float = DEFAULT_OVERLAP,
) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Build overlapping square cells covering the AOI.

    Returns: list of (cell_id, (west, south, east, north)).
    """
    west, south, east, north = aoi
    _w, _s, dlat_cell, dlat_step, dlng_cell, dlng_step = _grid_steps(aoi, cell_m, overlap)

    cells: list[tuple[str, tuple[float, float, float, float]]] = []
    row = 0
    lat = south
    while lat < north:
        col = 0
        lng = west
        while lng < east:
            cells.append(
                (
                    f"r{row}c{col}",
                    (
                        lng,
                        lat,
                        min(lng + dlng_cell, east),
                        min(lat + dlat_cell, north),
                    ),
                )
            )
            lng += dlng_step
            col += 1
        lat += dlat_step
        row += 1
    return cells


def load_scan_progress_cells(path: Path) -> dict[str, str]:
    """Load ``cells`` map from batch_grid_scan progress JSON (may be empty)."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    cells = data.get("cells")
    if not isinstance(cells, dict):
        return {}
    return {str(k): str(v) for k, v in cells.items()}


def is_excluded_scan_status(status: str | None) -> bool:
    """True for ocean / tiny clipped cells that should not be human-reviewed."""
    if status is None:
        return False
    return status == "water" or status == "tiny" or status.startswith("tiny:")


def land_review_cells(
    progress_cells: dict[str, str] | None = None,
    *,
    aoi: tuple[float, float, float, float] = STUDY_BBOX,
    cell_m: float = DEFAULT_CELL_M,
    overlap: float = DEFAULT_OVERLAP,
    island_geom=None,
) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Land grid cells for human grid-review QA (excludes water/tiny).

    Excludes cells marked water/tiny in scan progress. When ``island_geom`` is
    provided (city boundary polygon), also drops cells outside the city.
    """
    from shapely.geometry import box

    progress = progress_cells or {}
    out: list[tuple[str, tuple[float, float, float, float]]] = []
    for cell_id, bbox in build_grid(aoi, cell_m, overlap):
        if is_excluded_scan_status(progress.get(cell_id)):
            continue
        if island_geom is not None:
            w, s, e, n = bbox
            if not island_geom.intersects(box(w, s, e, n)):
                continue
        out.append((cell_id, bbox))
    return out


def load_island_geometry(path: Path):
    """Load Ann Arbor boundary GeoJSON as a shapely geometry (or None)."""
    if not path.exists():
        return None
    try:
        from shapely.geometry import shape
        from shapely.ops import unary_union

        data = json.loads(path.read_text())
        feats = data.get("features") or []
        geoms = [shape(f["geometry"]) for f in feats if f.get("geometry")]
        if not geoms:
            return None
        return unary_union(geoms)
    except Exception:  # noqa: BLE001
        return None


def bbox_to_polygon(bbox: tuple[float, float, float, float]) -> dict[str, Any]:
    """GeoJSON Polygon ring for a WGS84 bbox (west, south, east, north)."""
    w, s, e, n = bbox
    return {
        "type": "Polygon",
        "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
    }


def bbox_center(bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    """Return (lng, lat) centroid of a bbox."""
    w, s, e, n = bbox
    return ((w + e) / 2.0, (s + n) / 2.0)
