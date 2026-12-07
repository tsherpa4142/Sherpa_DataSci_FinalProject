"""Map model detections from image pixels to geographic coordinates.

Tile carries the image bytes, extent and dimensions. Each adapter supplies
pixel-space detections and the shared scan method constructs the GeoJSON."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

WGS84 = "EPSG:4326"


@dataclass(frozen=True)
class Tile:
    """
    One georeferenced image: raw bytes plus the ground extent they cover.

    Why: Packs everything a model needs for one scan into a single object so
    callers do not pass image/bbox/size separately every time.

    `bbox` is (west, south, east, north) in `crs`. `size` is (width, height)
    in pixels — a fallback if the model omits the size it actually ran at.
    """

    image: bytes
    bbox: tuple[float, float, float, float]
    crs: str = WGS84
    size: tuple[int, int] | None = None

    @classmethod
    def from_path(
        cls,
        path: str | Path,
        bbox: tuple[float, float, float, float],
        crs: str = WGS84,
        size: tuple[int, int] | None = None,
    ) -> Tile:
        """Build a Tile by reading image bytes from disk."""
        return cls(image=Path(path).read_bytes(), bbox=bbox, crs=crs, size=size)


class SegmentationModel(ABC):
    """
    Turns a georeferenced image into building-footprint polygons.

    Subclasses set `name` and implement `detect()`. They must not georeference —
    `scan()` does that once for everyone.

    Model tradeoffs (see concrete classes for detail):
      * SAM 3 — flexible, promptable, and the only engine here that also does
                entrance detection. Masks are raster-derived, so footprint
                boundaries are rounded/ragged rather than crisp.
    """

    #: Registry key / value written to each feature's `detector` property.
    name: str = "base"

    #: Whether this model can also locate entrances. Only SAM 3 can; entrance
    #: detection stays routed through SAM 3 no matter which footprint model is
    #: selected (see registry.entrance_model()).
    supports_entrances: bool = False

    @abstractmethod
    def detect(self, image: bytes) -> dict:
        """
        Run inference on one image (pixel space).

        Returns the CV-Scan `/detect` JSON shape:
          {image_width, image_height, engine, detections: [{id, label, confidence, bbox, polygon}]}
        where `polygon` is [[x, y], ...] with origin at the top-left.
        """

    def detect_entrances(self, image: bytes) -> dict:
        raise NotImplementedError(f"{self.name} does not support entrance detection")

    def scan(self, tile: Tile) -> dict:
        """
        Detect on `tile` and return a GeoJSON FeatureCollection in `tile.crs`.

        Why: Shared georeferencing keeps model outputs comparable. Pixel x/y are
        linearly mapped to lon/lat using the tile bbox (imagery is requested in
        WGS84, so this linear map is valid).

        Side effects: None beyond calling `detect()`.
        """
        result = self.detect(tile.image)

        west, south, east, north = tile.bbox
        fallback_w, fallback_h = tile.size or (0, 0)
        # Prefer the size the model actually ran at (it may have downscaled).
        iw = result.get("image_width") or fallback_w
        ih = result.get("image_height") or fallback_h
        if not iw or not ih:
            raise ValueError(
                f"{self.name}: cannot georeference — model reported no image size and "
                "the tile carries no fallback size"
            )

        features = []
        for i, d in enumerate(result.get("detections", [])):
            poly = d.get("polygon")
            if not poly:
                continue
            # Pixel (0,0) is top-left; map y increases downward while latitude increases northward.
            ring = [
                [west + (px / iw) * (east - west), north - (py / ih) * (north - south)]
                for px, py in poly
            ]
            if ring[0] != ring[-1]:
                ring.append(ring[0])  # close the polygon ring
            lng_c = sum(p[0] for p in ring) / len(ring)
            lat_c = sum(p[1] for p in ring) / len(ring)
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Polygon", "coordinates": [ring]},
                    "properties": {
                        "id": f"scan_{i}",
                        "lat": round(lat_c, 7),
                        "lng": round(lng_c, 7),
                        "label": d.get("label"),
                        "confidence": d.get("confidence"),
                        # Which engine produced this footprint (important in compare mode).
                        "detector": result.get("engine", self.name),
                        "model": self.name,
                    },
                }
            )

        return {
            "type": "FeatureCollection",
            "features": features,
            "crs": tile.crs,
            "engine": result.get("engine", self.name),
            "model": self.name,
            "count": len(features),
        }
