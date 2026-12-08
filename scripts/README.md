# Command-line tools

Run these commands from the repository root after setup. The Python commands below use the same local settings as the map.

| Command | What it does |
| --- | --- |
| `npm run db:start` | Starts the private local database, applies migrations and seeds an empty grid. |
| `.venv/bin/python scripts/data/fetch_boundary.py` | Rebuilds the included Ann Arbor boundary from the Census Michigan places archive. |
| `.venv/bin/python scripts/data/fetch_baseline.py --input /path/to/reference.geojson --load` | Clips a local WGS 84 polygon layer to Ann Arbor and loads it as an optional reference. |
| `.venv/bin/python scripts/scan/scan_city.py --samples` | Scans three example cells if they have not already been processed. |
| `.venv/bin/python scripts/scan/scan_city.py --all-city` | Continues the city grid and reports progress. |
| `.venv/bin/python scripts/data/export_dataset.py --status confirmed` | Writes dated GeoJSON, GeoPackage and zipped File Geodatabase files under `exports/`. |
| `.venv/bin/python scripts/database/backup_database.py --help` | Shows the backup options for the configured database. |
| `bash scripts/dev/export_project_report_pdf.sh` | Builds the paper from its LaTeX source. |

Use the checks under [qa/](qa/) to look for duplicate outlines or detections that need a closer look. The duplicate pass can merge matching records. To reproduce the report results, use the [archived counts and spatial query](../docs/PROJECT_REPORT.md).
