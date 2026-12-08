"""Fetch georeferenced NAIP Plus crops for SAM 3 segmentation.

Purpose
    Requests a JPEG from The National Map ImageServer for a WGS84 bbox and pixel
    size chosen by ``city_geometry.imagery_window``. Each grid cell scan depends
    on undistorted, georeferenced pixels so mask polygons map correctly to roofs.

Used by
    ``city_scan.finish``, live ``POST /api/scan`` flows in ``review_api.py``.
"""
from io import BytesIO

from PIL import Image
import requests

import config


def fetch_scan_image(bbox, size):
    """Fetch the requested WGS 84 crop and verify its dimensions and image content."""
    # Keep the service from changing the extent to fit the raster. Georeferencing
    # uses the same bounds and dimensions requested here.
    response = requests.get(config.SCAN_IMAGERY_URL, params={
        "bbox": ",".join(map(str, bbox)),
        "bboxSR": "4326", "imageSR": "4326",
        "size": ",".join(map(str, size)),
        "format": "jpg", "f": "image",
        "adjustAspectRatio": "false", "returnSquarePixels": "false",
    }, timeout=(10, 90))
    response.raise_for_status()
    if "image/" not in response.headers.get("Content-Type", ""):
        raise requests.HTTPError("The imagery service did not return an image.")
    with Image.open(BytesIO(response.content)) as image:
        if image.size != tuple(size):
            raise requests.HTTPError("The imagery service returned an unexpected raster size.")
        if all(lo == hi for lo, hi in image.convert("RGB").getextrema()):
            raise requests.HTTPError("The imagery service returned a blank crop.")
    return response.content
