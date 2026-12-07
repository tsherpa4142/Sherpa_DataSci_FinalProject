"""HTTP client from the Python review API to the SAM 3 model worker.

``RemoteCVScanModel`` POSTs a JPEG to ``CVSCAN_API_URL/detect`` (default port 8012)
and parses detection polygons back into GeoJSON features for ``scan_store.persist_scan``.

Registered in ``registry.py`` as ``sam3``. Keeps PyTorch out of the main ``.venv``.
"""
from __future__ import annotations

import requests

import config

from .base import SegmentationModel


class RemoteCVScanModel(SegmentationModel):
    """
    Proxy to a CV-Scan-Satellite engine running on another port.

    SAM 3 tradeoffs: promptable and flexible (it is the only engine here that also
    detects *entrances*), and its overlapping-window tiling finds small rural
    structures well. But its polygons come from raster masks, so building corners
    are rounded — weaker when you need crisp vertices. Slow on CPU for large areas.

    Inputs to constructor:
      name — engine id sent as the `engine` query param (e.g. "sam3").
      supports_entrances — True only for SAM 3.
      timeout — HTTP timeout in seconds (scans can take minutes on CPU).
    """

    def __init__(self, name: str, *, supports_entrances: bool = False, timeout: int = 1800, url: str | None = None):
        self.name = name
        self.supports_entrances = supports_entrances
        # Tiled satellite scans can take several minutes on MPS.
        self.timeout = timeout
        self.url = url or config.CVSCAN_API_URL

    def detect(self, image: bytes, *, mode: str = "satellite") -> dict:
        """
        POST the image to CV-Scan `/detect` with `mode=satellite`.

        Returns: The remote JSON body (pixel polygons + image size).
        Side effects: Network call; raises if the service is down or errors.
        """
        resp = requests.post(
            f"{self.url}/detect",
            params={"mode": mode, "engine": self.name},
            files={"file": ("area.jpg", image, "image/jpeg")},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def detect_entrances(self, image: bytes) -> dict:
        if not self.supports_entrances:
            return super().detect_entrances(image)
        result = self.detect(image, mode="streetview")
        result["detections"] = [row for row in result.get("detections", []) if
                                any(term in str(row.get("label", "")).lower() for term in ("door", "entrance"))]
        return result
