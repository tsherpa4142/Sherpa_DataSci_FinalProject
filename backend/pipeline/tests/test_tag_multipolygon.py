"""Regression: MultiPolygon confirmed roofs must not crash image revalidation."""
from __future__ import annotations

import io


def test_tag_image_filters_accepts_multipolygon():
    import review_api
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (120, 120, 120)).save(buf, format="PNG")
    img = buf.getvalue()
    west, south, east, north = -83.76, 42.23, -83.74, 42.25
    # MultiPolygon: two squares — previously coordinates[0] was a polygon (list of
    # rings), and _patch_for did p[0]-west on a ring → TypeError.
    multipoly = {
        "type": "MultiPolygon",
        "coordinates": [
            [
                [
                    [-83.751, 42.241],
                    [-83.749, 42.241],
                    [-83.749, 42.243],
                    [-83.751, 42.243],
                    [-83.751, 42.241],
                ]
            ],
            [
                [
                    [-83.748, 42.241],
                    [-83.746, 42.241],
                    [-83.746, 42.243],
                    [-83.748, 42.243],
                    [-83.748, 42.241],
                ]
            ],
        ],
    }
    features = [
        {
            "type": "Feature",
            "geometry": multipoly,
            "properties": {"filter_reason": None},
        }
    ]
    review_api._tag_image_filters(features, img, (west, south, east, north), None, None)
    # Should not raise; filter_reason may stay None on a gray patch.
    assert "filter_reason" in features[0]["properties"]
