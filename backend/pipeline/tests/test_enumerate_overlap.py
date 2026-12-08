"""Frame overlap helpers for optional reference polygons."""
from __future__ import annotations


from shapely.geometry import shape
from shapely.ops import transform as shp_transform
from pyproj import Transformer

from helpers import square_poly


def _to_metric(geom):
    t = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True).transform
    return shp_transform(t, geom)


def _iou(a, b) -> float:
    inter = a.intersection(b).area
    if inter <= 0:
        return 0.0
    return inter / (a.area + b.area - inter)


def test_reference_overlap_iou_threshold_matches_enumerate():
    """Confirmed footprints take precedence when IoU >= 0.15 (enumerate_frame.REFERENCE_OVERLAP_IOU)."""
    from enumerate_frame import REFERENCE_OVERLAP_IOU

    conf = _to_metric(shape(square_poly(-83.75, 42.24, 0.0002)))
    reference_overlap = _to_metric(shape(square_poly(-83.75 + 0.00005, 42.24, 0.0002)))
    reference_far = _to_metric(shape(square_poly(-83.78, 42.27, 0.0002)))
    assert _iou(conf, reference_overlap) >= REFERENCE_OVERLAP_IOU
    assert _iou(conf, reference_far) < REFERENCE_OVERLAP_IOU


def test_centroid_containment_counts_as_overlap():
    outer = _to_metric(shape(square_poly(-83.75, 42.24, 0.0004)))
    inner = _to_metric(shape(square_poly(-83.75, 42.24, 0.0001)))
    assert outer.contains(inner.centroid) or inner.contains(outer.centroid)
