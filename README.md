# Ann Arbor Building Footprints

**DATASCI 507 final project**

[Final report (PDF, 5 pages)](docs/PROJECT_REPORT.pdf) · [Repository link for submission (TXT)](docs/GITHUB.txt) · [Documentation index](docs/README.md)

This project traces roofs in Ann Arbor, Michigan, from aerial imagery. A Python scanner divides the city into 500 m cells, runs SAM 3 on each crop and saves the resulting outlines in PostGIS. Use the map to check an outline against the imagery, correct it and export the layer.

On November 23, 2026, the scan completed all 365 cells in the city grid and saved 21,644 exportable roof polygons. The median polygon area was 267.45 m². The report shows scan progress, where the pipeline retained outlines, and how many fell into each size group.

## Run the map

Install Python 3.11, Node.js with npm, and PostgreSQL with the matching PostGIS extension. This project has been run with PostgreSQL 17. The database launcher looks for the PostgreSQL binaries through Homebrew or `pg_config`. Set `PG_BIN_DIR` in the environment if you have several installations.

```sh
cp -n .env.example .env
npm run setup
npm run dev
```

Open [the local map](http://127.0.0.1:5181). On first launch, the app creates a local database and builds the scan grid from the included city boundary. Configure the [model worker](backend/model_service/README.md) before collecting detections. The report, figures and archived counts are available in the repository without starting the app.

## Scan the city

With the database, review API and model worker running, use a second terminal in the repository root.

```sh
.venv/bin/python scripts/scan/scan_city.py --samples
.venv/bin/python scripts/scan/scan_city.py --all-city
```

Run the sample scan to check cells near campus, downtown and the Old West Side before starting the full grid. City scans save retained outlines with the status `confirmed` so they appear in exports. Look at the review history for explicit confirmations or rejections.

In **Review**, compare an outline with the imagery before keeping or rejecting it. Use **Edit footprints** to merge pieces of one roof or split joined roofs. From **Database**, download the confirmed layer as GeoJSON, GeoPackage, a zipped File Geodatabase, or a CSV of attributes. The ArcGIS tab explains how to open the geodatabase and join records by `det_id`.

## Code guide

| Task | Where to start |
| --- | --- |
| Follow a crop from the scan grid to PostGIS | [Backend guide](backend/README.md) |
| Configure the pretrained checkpoint | [Model worker](backend/model_service/README.md) |
| Find command-line scans, exports and backups | [Scripts](scripts/README.md) |
| Work on the map and review tools | [Frontend](frontend/README.md) |
| Run the checks | [Tests](tests/README.md) |
