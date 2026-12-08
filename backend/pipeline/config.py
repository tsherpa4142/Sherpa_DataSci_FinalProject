"""Ann Arbor study constants and environment settings (Python).

Loads paths, CRS (EPSG:4326 / 32617), grid size (``GRID_CELL_M``), imagery URLs,
database URL, and SAM 3 worker address from ``.env``. Imported by every pipeline module.
"""
import getpass
import os
from pathlib import Path
from urllib.parse import urlsplit

from psycopg.conninfo import conninfo_to_dict, make_conninfo

APP_TITLE = "Ann Arbor Footprints"
STUDY_AREA = "ann_arbor"
STUDY_SCHEMA = "a2_footprints"
STUDY_BBOX = (-83.85, 42.20, -83.60, 42.36)
MAP_CENTER = (42.2808, -83.7430)
MAP_ZOOM = 13
METRIC_SRID = 32617
METRIC_CRS = f"EPSG:{METRIC_SRID}"
WGS84 = "EPSG:4326"
CENSUS_GEOID = "2603000"
CENSUS_BOUNDARY_URL = "https://www2.census.gov/geo/tiger/TIGER2025/PLACE/tl_2025_26_place.zip"
MICROSOFT_BASELINE_URL = "https://minedbuildings.z5.web.core.windows.net/legacy/usbuildings-v2/Michigan.geojson.zip"

PIPELINE_DIR = Path(__file__).resolve().parent
REPO_DIR = PIPELINE_DIR.parent.parent
DATA_DIR = PIPELINE_DIR / "data"
REFERENCE_DIR = DATA_DIR / "reference"
STRATA_DIR = DATA_DIR / "reference-strata"
CANDIDATES_DIR = DATA_DIR / "candidates"
TILES_DIR = DATA_DIR / "tiles"
EXPORT_DIR = DATA_DIR / "export"
FRONTEND_DATA_DIR = REPO_DIR / "frontend" / "public" / "data"
CITY_BOUNDARY_PATH = REPO_DIR / "frontend" / "public" / "city-boundary.geojson"
GRID_SCAN_PROGRESS_PATH = DATA_DIR / "city_scan_progress.json"
REFERENCE_STRATA_PATH = STRATA_DIR / "reference_strata.geojson"
DATABASE_SCHEMA: str | None = None
DATABASE_DIR = REPO_DIR / "db_schema"
DB_PATH = DATABASE_DIR / "review.sqlite"
SCHEMA_PATH = DATABASE_DIR / "schema.sql"
POSTGRES_SCHEMA_PATH = SCHEMA_PATH

SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
SUPABASE_ANON_KEY = os.environ.get("SUPABASE_ANON_KEY", "")
DATABASE_MODE = os.environ.get("DATABASE_MODE", "local").strip().lower()
if DATABASE_MODE not in {"local", "supabase"}:
    raise ValueError("DATABASE_MODE must be local or supabase.")

LOCAL_DB_DIR = REPO_DIR / ".local-db"
LOCAL_DB_SOCKET = LOCAL_DB_DIR / "socket"
LOCAL_DB_NAME = "ann_arbor"
LOCAL_DB_USER = getpass.getuser()
LOCAL_DB_PORT = 55492
LOCAL_DATABASE_URL = make_conninfo(
    host=str(LOCAL_DB_SOCKET), port=LOCAL_DB_PORT, dbname=LOCAL_DB_NAME, user=LOCAL_DB_USER,
)
DATABASE_URL = LOCAL_DATABASE_URL if DATABASE_MODE == "local" else os.environ.get("SUPABASE_DB_URL", "")
DATABASE_MIGRATION_URL = DATABASE_URL
ALLOW_LOCAL_DATABASE = False


def is_managed_local_database(url: str) -> bool:
    """Match the app-owned socket settings before allowing local writes."""
    return DATABASE_MODE == "local" and url == LOCAL_DATABASE_URL


def require_dedicated_project(url: str) -> None:
    """Ensure the Postgres connector and the explicitly selected project agree."""
    api = urlsplit(SUPABASE_URL)
    pg = urlsplit(url)
    project, separator, domain = (api.hostname or "").partition(".")
    if api.scheme != "https" or not separator or domain != "supabase.co" or not project:
        raise RuntimeError("Set SUPABASE_URL to the HTTPS URL of the dedicated Ann Arbor project.")
    params = conninfo_to_dict(url)
    host = params.get("host", "")
    user = params.get("user", "")
    if params.get("hostaddr") or host != pg.hostname or params.get("port", "5432") != "5432":
        raise RuntimeError("Use the default port 5432 and do not override the supplied database hostname.")
    direct = host == f"db.{project}.supabase.co"
    pooled = host.endswith(".pooler.supabase.com") and user.endswith(f".{project}")
    if not (direct or pooled) or pg.scheme not in {"postgres", "postgresql"}:
        raise RuntimeError("SUPABASE_DB_URL must point to the same project as SUPABASE_URL.")


TILE_ZOOM = 19
TILE_SIZE = 256
ESRI_TILE_URL = os.getenv("ESRI_TILE_URL", "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}")
SCAN_IMAGERY_URL = os.getenv("SCAN_IMAGERY_URL", "https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPPlus/ImageServer/exportImage")
SCAN_IMAGERY_ATTRIBUTION = "Map services and data available from U.S. Geological Survey, National Geospatial Program."
DETECT_AOI = STUDY_BBOX
REVIEW_API_PORT = int(os.getenv("REVIEW_API_PORT", "8011"))
CVSCAN_API_URL = os.getenv("CVSCAN_API_URL", "http://127.0.0.1:8012").rstrip("/")
DETECT_ENGINE = "sam3"
GRID_CELL_M = int(os.getenv("GRID_CELL_M", "500"))
GRID_REVIEW_CELL_M = float(os.getenv("GRID_REVIEW_CELL_M", "200"))
GRID_REVIEW_OVERLAP = 0.0
GRID_CONTEXT_M = 30
MIN_CROP_M = 160
MIN_CROP_PX = 480
POLYGON_SIMPLIFY_M = float(os.getenv("POLYGON_SIMPLIFY_M", "0.20"))
COVER_THRESHOLD = 0.30
MIN_BUILDING_AREA_M2 = float(os.getenv("MIN_BUILDING_AREA_M2", "5"))
MAX_BUILDING_AREA_M2 = float(os.getenv("MAX_BUILDING_AREA_M2", "24000"))
MIN_COMPACTNESS = float(os.getenv("MIN_COMPACTNESS", "0.07"))
DEDUP_IOU = float(os.getenv("DEDUP_IOU", "0.60"))
VEG_GREEN_FRAC = float(os.getenv("VEG_GREEN_FRAC", "0.76"))
VEG_MAX_LUMA_STD = float(os.getenv("VEG_MAX_LUMA_STD", "20"))
FIELD_EARTH_FRAC = float(os.getenv("FIELD_EARTH_FRAC", "0.95"))
FIELD_MAX_LUMA_STD = float(os.getenv("FIELD_MAX_LUMA_STD", "10"))
SCAN_TARGET_MPP = float(os.getenv("SCAN_TARGET_MPP", "0.30"))
SCAN_MAX_PX = int(os.getenv("SCAN_MAX_PX", "2048"))
SAM3_MODEL_VERSION = os.getenv("SAM3_MODEL_VERSION", "").strip()
SAMPOLYBUILD_MODEL_VERSION = os.getenv("SAMPOLYBUILD_MODEL_VERSION", "").strip()
