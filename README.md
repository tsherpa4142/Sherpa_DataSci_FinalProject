# Ann Arbor Building Footprints

**DATASCI 507 final project · Tseten Sherpa · University of Michigan**

[Final report (IEEE PDF, 5 pages)](docs/PROJECT_REPORT.pdf) · [Repository link for submission (TXT)](docs/GITHUB.txt) · [Documentation index](docs/README.md)

This project turns aerial imagery of Ann Arbor, Michigan, into a map of candidate roof outlines. A Python pipeline divides the city into 500 m grid cells, sends image crops to a pretrained SAM 3 checkpoint from Hugging Face, and stores the resulting polygons in PostGIS. The review map lets you inspect outlines, correct their geometry, and export them for use in GIS.

## Results

The November 23, 2026 scan produced the following results. The [archived counts](docs/report_counts.json), [summary query](docs/report_counts.sql), and [reproduction notes](docs/PROJECT_REPORT.md) are available for review without running the app.

| Measurement | Result |
| --- | ---: |
| Grid cells completed | 365 of 365 |
| Grid area inside the city boundary | 75.83 km² |
| Exportable roof polygons | 21,644 |
| Rejected detections | 81 |
| Median exportable polygon area | 267.45 m² |

[Map of polygons by grid cell](docs/scan_grid.pdf) · [Scan progress](docs/scan_progress.pdf) · [Distribution of footprint areas](docs/footprint_areas.pdf) · [Position-shift simulation](docs/offset_simulation.pdf)

The grid count measures where the scan completed. The polygon count measures what the pipeline retained. Estimating how many buildings it found or missed would require roofs traced independently from the imagery.

## Run the map

Use macOS or Linux with Python 3.11, Node.js and npm, and PostgreSQL with the matching PostGIS extension. The project was tested with PostgreSQL 17 and Node.js 26. The locked frontend dependencies also support Node.js 22.22.2 or later in the 22.x series.

```sh
git clone https://github.com/tsherpa4142/Sherpa_DataSci_FinalProject.git
cd Sherpa_DataSci_FinalProject
cp -n .env.example .env
npm run setup
npm run dev
```

Open the [local review map](http://127.0.0.1:5181). Setup installs the Python pipeline and the frontend dependencies. The first launch creates a PostGIS database under `.local-db/` and seeds the scan grid using the checked-in city boundary. A fresh database starts with an empty footprint layer. If the launcher finds the wrong PostgreSQL installation, set `PG_BIN_DIR` to the directory containing the matching `pg_ctl` and `pg_config` binaries.

| Service | Local address |
| --- | --- |
| Review map | [http://127.0.0.1:5181](http://127.0.0.1:5181) |
| Python review API and endpoint docs | [http://127.0.0.1:8011/docs](http://127.0.0.1:8011/docs) |
| SAM 3 worker health | [http://127.0.0.1:8012/health](http://127.0.0.1:8012/health) |

### Enable roof detection

The local map and report are available before installing the model. To run a new scan, follow the [SAM 3 worker guide](backend/model_service/README.md) to install the separate Python environment, request access through Hugging Face, and download the pinned checkpoint. In `.env`, set `SAM3_MODEL_DIR` to the downloaded snapshot directory and `SAM3_MODEL_VERSION` to the revision shown in the guide. The database records that version with each scan.

Restart `npm run dev` after configuring the worker. You can also run `npm run dev:model` separately. In the worker's health response, `configured` checks the model path and `model_loaded` becomes true after a detection request loads the weights.

## Scan, review and export

With the database and worker running, use a second terminal at the repository root. Start with one of the example cells near campus, downtown or the Old West Side.

```sh
.venv/bin/python scripts/scan/scan_city.py --samples --limit 1
```

To continue across the remaining city grid, run the citywide command. It prints progress as JSON and skips cells that already have a completed pass.

```sh
.venv/bin/python scripts/scan/scan_city.py --all-city
```

| Task | Where to do it |
| --- | --- |
| Inspect an outline against the imagery and keep or reject it | **Review** |
| Merge pieces of one roof or split joined roofs | **Edit footprints** |
| Inspect review history or download GeoJSON, GeoPackage, a zipped File Geodatabase, or CSV attributes | **Database** |
| Open the geodatabase and join the attributes by `det_id` | **ArcGIS** |

City-grid scans assign the status `confirmed` to retained polygons at insertion. This makes them eligible for export. Explicit review decisions are recorded as separate events. The review map and the scan may show imagery from different acquisition dates.

For a command-line export of the confirmed layer, run the following from the repository root. The script writes dated files to `exports/`.

```sh
.venv/bin/python scripts/data/export_dataset.py --status confirmed
```

## How a crop becomes a footprint

1. The [grid builder](backend/pipeline/city_geometry.py) projects the Census city boundary to UTM zone 17N, creates the cells, and clips the study area at the city limits.
2. The [city scanner](backend/pipeline/city_scan.py) claims a cell and fetches a georeferenced RGB crop from USGS NAIP Plus. It includes 30 m of padding to give the model context at cell edges.
3. The [SAM 3 worker](backend/model_service/sam3_service.py) runs the prompts `building`, `roof`, `warehouse`, and `structure`. It traces polygons from the resulting masks and suppresses overlapping detections.
4. The [model adapter](backend/pipeline/models/base.py) converts image pixels to geographic coordinates. The scanner assigns each outline to a cell by its representative point, and the [storage layer](backend/pipeline/scan_store.py) checks size, shape, and overlap before saving.
5. The [review API](backend/pipeline/review_api.py) serves the grid, polygons, edit history, and exports to the [React map](frontend/README.md). GeoJSON uses WGS 84 coordinates. Footprint areas are measured in UTM zone 17N.

## Reproduce the report

The checked-in [figures and results](docs/PROJECT_REPORT.md) can be rebuilt from the archived JSON with Python, Matplotlib, pyproj and Shapely. The same plotting script runs the position-shift simulation on hypothetical square footprints. The paper builds with pdfLaTeX and the IEEEtran class. Run these commands from the repository root after installing those dependencies.

```sh
python3 scripts/data/plot_report.py
bash scripts/dev/export_project_report_pdf.sh
```

To calculate a new set of results after a scan, use the [read-only PostGIS query](docs/report_counts.sql). The repository contains the city boundary, code, report, and aggregate results. A fresh scan fetches imagery and writes the new footprints to a local database. Download the model checkpoint separately to run that scan. Results may differ if the imagery service returns newer imagery.

## Developer checks

```sh
npm test
npm run build
TEST_DATABASE_URL=postgresql://localhost/cv_review_test npm run test:backend
```

The Python suite needs a disposable local PostGIS database and an account that can create the extension and a temporary schema. See the [test setup](tests/README.md) for details. The [backend guide](backend/README.md) follows a scan through the Python code, and the [command-line guide](scripts/README.md) lists the scan, export, backup, and report tools.
