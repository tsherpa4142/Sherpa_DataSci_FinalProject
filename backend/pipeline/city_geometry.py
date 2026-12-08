"""Build the city grid, request image windows and clip outlines to Ann Arbor.

Cells use UTM zone 17N for distances. A roof belongs to the cell containing
its representative point, even when its edges cross into neighboring cells."""
from functools import lru_cache
import json
import math

from pyproj import Geod, Transformer
from shapely import make_valid
from shapely.geometry import MultiPolygon, Point, Polygon, box, mapping, shape
from shapely.ops import transform, unary_union

import config

GEOD = Geod(ellps='WGS84')
TO_METRIC = Transformer.from_crs(config.WGS84, config.METRIC_CRS, always_xy=True).transform
TO_WGS = Transformer.from_crs(config.METRIC_CRS, config.WGS84, always_xy=True).transform


def polygons(geometry):
    """Extract polygonal pieces; clipping may also return touch-only lines."""
    if isinstance(geometry, Polygon):
        return [] if geometry.is_empty else [geometry]
    return [polygon for part in getattr(geometry, "geoms", ()) for polygon in polygons(part)]


@lru_cache
def _load(path, version):
    document = json.loads(path.read_text())
    parts = [shape(feature["geometry"]) for feature in document["features"]]
    result = unary_union([make_valid(part) for part in parts])
    if result.is_empty or not result.is_valid or not result.covers(Point(*reversed(config.MAP_CENTER))):
        raise ValueError("Boundary is not a valid Ann Arbor city polygon.")
    return result


def boundary(path=None):
    """Load the city polygon and refresh the cache if the boundary file changes."""
    path = path or config.CITY_BOUNDARY_PATH
    if not path.exists():
        raise ValueError("City boundary missing. Run scripts/data/fetch_boundary.py first.")
    return _load(path, path.stat().st_mtime_ns)


def scan_cells(city, size_m=None):
    """Yield stable grid IDs, metric origins and clipped WGS 84 polygons."""
    size = size_m or config.GRID_CELL_M
    if not 50 <= size <= 500:
        raise ValueError("GRID_CELL_M must be between 50 and 500.")
    metric = transform(TO_METRIC, city)
    west, south, east, north = metric.bounds
    for row in range(math.floor(south / size), math.ceil(north / size)):
        for col in range(math.floor(west / size), math.ceil(east / size)):
            x, y = col * size, row * size
            clipped = metric.intersection(box(x, y, x + size, y + size))
            parts = polygons(clipped)
            if parts and clipped.area > 0:
                yield f"{size}m-{row}-{col}", x, y, size, transform(TO_WGS, MultiPolygon(parts))


def imagery_window(bbox):
    """Fit the requested extent to raster limits and return matching bounds and size."""
    west, south, east, north = bbox
    lng, lat = (west + east) / 2, (south + north) / 2
    delta = 0.001
    meters_lng = GEOD.inv(lng - delta/2, lat, lng + delta/2, lat)[2] / delta
    meters_lat = GEOD.inv(lng, lat - delta/2, lng, lat + delta/2)[2] / delta
    width_deg = max(east - west, config.MIN_CROP_M / meters_lng)
    height_deg = max(north - south, config.MIN_CROP_M / meters_lat)
    min_aspect = config.MIN_CROP_PX / config.SCAN_MAX_PX
    width_deg, height_deg = max(width_deg, height_deg * min_aspect), max(height_deg, width_deg * min_aspect)
    scale = max(config.MIN_CROP_PX / min(width_deg, height_deg), meters_lng / config.SCAN_TARGET_MPP)
    scale = min(scale, config.SCAN_MAX_PX / max(width_deg, height_deg))
    width, height = math.ceil(width_deg * scale), math.ceil(height_deg * scale)
    width_deg, height_deg = width / scale, height / scale
    return (lng - width_deg / 2, lat - height_deg / 2,
            lng + width_deg / 2, lat + height_deg / 2), (width, height)


def clip_features(features, city, owner=None):
    """Keep roofs anchored in the requested tile and clip to the city limits."""
    scope = transform(TO_METRIC, city)
    for feature in features:
        geom = make_valid(shape(feature["geometry"]))
        metric = transform(TO_METRIC, geom)
        if owner is not None:
            # Half-open edges give a point on a shared boundary just one owner.
            center = metric.representative_point()
            x1, y1, x2, y2 = owner
            if not (x1 <= center.x < x2 and y1 <= center.y < y2):
                continue
        # Simplifying a clipped boundary can put vertices outside the city.
        # Intersect again before transforming back to WGS 84.
        clipped = metric.intersection(scope).simplify(config.POLYGON_SIMPLIFY_M, preserve_topology=True).intersection(scope)
        parts = polygons(clipped)
        if parts:
            exact = transform(TO_WGS, MultiPolygon(parts) if len(parts) > 1 else parts[0])
            yield {**feature, "geometry": mapping(exact)}
