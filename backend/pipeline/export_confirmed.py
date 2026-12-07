"""Write confirmed footprints to a zipped File Geodatabase for ArcGIS Pro.

The OpenFileGDB writer runs through pyogrio. Geometries are projected to the
study area's metric CRS and det_id preserves the database identifier."""
from __future__ import annotations

import os
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import pyogrio
from shapely.geometry import MultiPolygon

import areas


LAYER_NAME = "confirmed_buildings"

# Tabular columns shared with GeoJSON / GPKG / CSV. OBJECTID is omitted from the
# GDB attribute table because OpenFileGDB uses it as the native OID column (FID=OBJECTID);
# including it as a regular field gets rewritten to OBJECTID_ and confuses ArcGIS.
GDB_ATTR_FIELDS = (
    "det_id",
    "model",
    "confidence",
    "area_m2",
    "compactness",
    "scan_id",
    "lng",
    "lat",
)

GDB_FIELD_ORDER = ("OBJECTID",) + GDB_ATTR_FIELDS

# Columns that are ids, not measurements. Written as Integer64 so ArcGIS shows
# det_id as 1254 rather than 1254.0 — it is the documented join key.
INT_FIELDS = ("det_id", "scan_id")


def openfilegdb_writable() -> bool:
    """True when the bundled GDAL can write OpenFileGDB.

    Asks pyogrio — the library that performs the write — rather than probing for
    an ``ogrinfo`` binary. The two answers are independent: a venv installed from
    requirements.txt has a GDAL 3.6+ wheel and no CLI at all, and that host can
    write a File Geodatabase perfectly well.
    """
    try:
        return pyogrio.list_drivers(write=True).get("OpenFileGDB") is not None
    except Exception:  # noqa: BLE001 - treat any driver-probe failure as "no"
        return False


def _as_multipolygon(geom):
    """Normalize Polygon / MultiPolygon for a single GDB feature-class type."""
    if geom is None or geom.is_empty:
        return None
    if geom.geom_type == "Polygon":
        return MultiPolygon([geom])
    if geom.geom_type == "MultiPolygon":
        return geom
    if geom.geom_type == "GeometryCollection":
        polys = [g for g in geom.geoms if g.geom_type in ("Polygon", "MultiPolygon")]
        if not polys:
            return None
        parts = []
        for g in polys:
            if g.geom_type == "Polygon":
                parts.append(g)
            else:
                parts.extend(list(g.geoms))
        return MultiPolygon(parts) if parts else None
    return None


def confirmed_geodataframe(records: list[dict], geoms: list) -> gpd.GeoDataFrame:
    """Build the shared export frame in WGS84, then project to the area UTM CRS.

    Non-polygon / empty geometries are skipped. ``gdf.attrs["skipped"]`` holds
    how many rows were dropped so ArcGIS downloads can surface a warning.
    """
    clean_geoms = []
    clean_records = []
    skipped = 0
    for rec, geom in zip(records, geoms):
        mp = _as_multipolygon(geom)
        if mp is None:
            skipped += 1
            continue
        clean_geoms.append(mp)
        clean_records.append({k: rec.get(k) for k in GDB_ATTR_FIELDS})
    if not clean_records:
        raise ValueError("No polygon geometries to export")
    gdf = gpd.GeoDataFrame(clean_records, geometry=clean_geoms, crs="EPSG:4326")
    # Keep id columns integral. A single NULL scan_id makes pandas widen the whole
    # column to float64, which reaches ArcGIS as "9.0" — pandas' nullable Int64
    # holds the same missing values without giving up the integer type.
    for col in INT_FIELDS:
        if col in gdf.columns:
            gdf[col] = gdf[col].astype("Int64")
    gdf.attrs["skipped"] = skipped
    metric = areas.current_area().metric_crs
    return gdf.to_crs(metric)


def build_confirmed_gdb_zip(records: list[dict], geoms: list) -> tuple[bytes, str, int]:
    """Write a zipped File Geodatabase of confirmed footprints.

    Returns ``(zip_bytes, download_filename, skipped_non_polygon)``.
    Raises ``RuntimeError`` when OpenFileGDB is unavailable or the write fails,
    ``ValueError`` when there is nothing to write.
    """
    if not openfilegdb_writable():
        raise RuntimeError(
            "OpenFileGDB write support is not available (need GDAL ≥ 3.6). "
            "Use the GeoPackage download instead, or reinstall the pipeline "
            "requirements to get a current pyogrio/GDAL wheel."
        )

    gdf = confirmed_geodataframe(records, geoms)
    skipped = int(gdf.attrs.get("skipped") or 0)
    area = areas.current_area()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    # Whole-area export today; "full" stands in for a bbox slug.
    zip_name = f"{area.slug}_footprints_full_{stamp}.gdb.zip"
    gdb_folder_name = f"{area.slug}_footprints_full_{stamp}.gdb"

    tmp_root = tempfile.mkdtemp(prefix="confirmed_gdb_")
    try:
        gdb_path = os.path.join(tmp_root, gdb_folder_name)
        zip_path = os.path.join(tmp_root, zip_name)

        # Drop empty / null geometries before write.
        gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty].copy()
        if gdf.empty:
            raise ValueError("No polygon geometries to export")

        try:
            # Layer creation options mirror what the old ogr2ogr call passed, so
            # the layer ArcGIS sees is unchanged: OBJECTID as the native OID,
            # Esri's SHAPE geometry column, and calculated Shape_Area/Length.
            #
            # TARGET_ARCGIS_VERSION keeps 64-bit integers as Integer64. Without
            # it GDAL widens them to Float64 for pre-3.2 compatibility, which
            # shows det_id as "1254.0" and makes it a float join key — exactly
            # the field the ArcGIS guide tells analysts to join on. The cost is
            # that the .gdb no longer opens in ArcGIS Pro older than 3.2.
            gdf.to_file(
                gdb_path,
                driver="OpenFileGDB",
                layer=LAYER_NAME,
                engine="pyogrio",
                FID="OBJECTID",
                GEOMETRY_NAME="SHAPE",
                CREATE_SHAPE_AREA_AND_LENGTH_FIELDS="YES",
                TARGET_ARCGIS_VERSION="ARCGIS_PRO_3_2_OR_LATER",
            )
        except Exception as e:  # noqa: BLE001 - surfaced to the client as 500
            raise RuntimeError(f"File Geodatabase conversion failed: {e}") from e

        if not Path(gdb_path).is_dir():
            raise RuntimeError("File Geodatabase conversion produced no .gdb folder")

        # Confirm the layer reopens before handing back a zip the reviewer would
        # only discover was broken inside ArcGIS Pro.
        try:
            info = pyogrio.read_info(gdb_path, layer=LAYER_NAME)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"Wrote .gdb but validation failed: {e}") from e
        if int(info.get("features", 0)) != len(gdf):
            raise RuntimeError(
                f"Wrote .gdb but it holds {info.get('features')} features, "
                f"expected {len(gdf)}"
            )

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for dirpath, _dirnames, filenames in os.walk(gdb_path):
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    arc = os.path.join(
                        gdb_folder_name, os.path.relpath(full, gdb_path)
                    )
                    zf.write(full, arcname=arc)

        return Path(zip_path).read_bytes(), zip_name, skipped
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
