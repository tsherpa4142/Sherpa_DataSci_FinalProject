# DATASCI 507 final project

Ann Arbor Building Footprints · Tseten Sherpa · University of Michigan

## Submission files

- [Final report (PDF, 5 pages)](PROJECT_REPORT.pdf) — IEEE conference paper with the method, results, four figures and references.
- [GitHub repository link (TXT)](GITHUB.txt) — The text file requested for submission.
- [Project code and setup](../README.md#run-the-map) — Requirements and commands to run the Python scanner and review map.

## Results and reproducibility

- [Results and reproduction notes](PROJECT_REPORT.md) — Scan totals and commands to rebuild the report or repeat the analysis.
- [Archived scan results (JSON)](report_counts.json) and [summary query (SQL)](report_counts.sql).
- [Map of output by grid cell](scan_grid.pdf), [scan progress](scan_progress.pdf), [distribution of footprint areas](footprint_areas.pdf), and [position-shift simulation](offset_simulation.pdf).
- [Report source (LaTeX)](PROJECT_REPORT.tex).

The report, figures and archived results are available as files. Running a new scan requires PostGIS and access to the [SAM 3 checkpoint](../backend/model_service/README.md).
