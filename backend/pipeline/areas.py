"""Study area registry (Python).

Defines the Ann Arbor ``Area`` record: URL slug, PostGIS schema name ``a2_footprints``,
map center, metric CRS, and paths to boundary/baseline GeoJSON. FastAPI reads
``X-CV-Area`` via helpers in this module.
"""
from dataclasses import dataclass
from pathlib import Path

from fastapi import Header, HTTPException

import config


@dataclass(frozen=True)
class Area:
    """Storage, projection and map defaults for one study area."""
    slug: str
    label: str
    schema: str
    bbox: tuple[float, float, float, float]
    map_center: tuple[float, float]
    map_zoom: int
    metric_crs: str
    reference_dir: Path
    strata_dir: Path
    frontend_data_dir: Path
    export_dir: Path
    boundary_path: Path
    grid_review_cell_m: float
    grid_review_overlap: float
    data_available: bool


DEFAULT_AREA = config.STUDY_AREA
AREAS = {
    DEFAULT_AREA: Area(
        slug=DEFAULT_AREA,
        label=config.APP_TITLE,
        schema=config.STUDY_SCHEMA,
        bbox=config.STUDY_BBOX,
        map_center=config.MAP_CENTER,
        map_zoom=config.MAP_ZOOM,
        metric_crs=config.METRIC_CRS,
        reference_dir=config.REFERENCE_DIR,
        strata_dir=config.STRATA_DIR,
        frontend_data_dir=config.FRONTEND_DATA_DIR,
        export_dir=config.EXPORT_DIR,
        boundary_path=config.CITY_BOUNDARY_PATH,
        grid_review_cell_m=config.GRID_REVIEW_CELL_M,
        grid_review_overlap=config.GRID_REVIEW_OVERLAP,
        data_available=True,
    )
}


def current_area() -> Area:
    """Return the configured Ann Arbor study area."""
    return AREAS[DEFAULT_AREA]


async def resolve_area(x_cv_area: str = Header(default=DEFAULT_AREA, alias="X-CV-Area")) -> Area:
    """Resolve the request header against the supported study area."""
    if x_cv_area.strip().lower() != DEFAULT_AREA:
        raise HTTPException(404, "Unknown study area")
    return current_area()
