# City scan results and reproduction

[Documentation index](README.md) · [Final report (PDF)](PROJECT_REPORT.pdf)

## November 23, 2026 scan

| Measurement | Archived result |
| --- | ---: |
| 500 m cells completed | 365 of 365 |
| Area of the cells inside the city boundary | 75.83 km² |
| Exportable roof polygons | 21,644 |
| Rejected detections | 81 |
| Explicit confirmation events | 32 |
| Median exportable polygon area | 267.45 m² |

The scan used a pretrained SAM 3 checkpoint from Hugging Face. It ran four text prompts and applied geometric filters before saving roof outlines. A completed grid cell records where the scanner ran. Counts of retained polygons do not measure how many actual roofs the model found or missed.

The [archived scan results](report_counts.json) include cell-level counts, completion timestamps, area groups and the checkpoint revision. The [read-only query](report_counts.sql) produced them. The paper cites the [scan-results-v1 snapshot](https://github.com/tsherpa4142/Sherpa_DataSci_FinalProject/tree/scan-results-v1/docs). The full database and model weights are stored separately.

## Rebuild the PDF and figures

The report uses the US Letter layout from the [IEEE conference template](https://conferences.ieeeauthorcenter.ieee.org/write-your-paper/authoring-tools-and-templates/). From the repository root, use pdfLaTeX with IEEEtran, graphicx, amsmath and hyperref.

```sh
bash scripts/dev/export_project_report_pdf.sh
```

The figures are already in the repository. The map and two charts use the archived scan results. The [position-shift simulation](offset_simulation.pdf) uses square footprints of 25, 100 and 400 m² and shifts them in 0.25 m steps to illustrate how intersection over union responds to an offset. To redraw the figures, install Matplotlib, pyproj and Shapely in a Python environment and run the plotting script before rebuilding the report.

```sh
python3 -m pip install matplotlib pyproj shapely
python3 scripts/data/plot_report.py
```

## Repeat the analysis

Run the scanner after setting up the [model worker](../backend/model_service/README.md) and the [local app](../README.md#run-the-map). On a populated Ann Arbor database, use the following query to calculate a new set of totals. A fresh database starts with an empty footprint inventory. A later scan can produce different counts.

```sh
psql -X -qAt -v ON_ERROR_STOP=1 -h "$PWD/.local-db/socket" -p 55492 \
  -d ann_arbor -f docs/report_counts.sql -o /tmp/ann-arbor-counts.json
diff -u docs/report_counts.json /tmp/ann-arbor-counts.json
```
