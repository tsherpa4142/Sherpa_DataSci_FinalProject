# Results and reproduction

[Documentation index](README.md) · [Final report (PDF)](PROJECT_REPORT.pdf)

The November 23, 2026 scan completed all 365 cells in the 500 m grid. In the database snapshot, 21,644 polygons were eligible for export and 81 were rejected. City scans assign export status when they save a polygon. The event history records 32 explicit confirmation actions.

## Check the comparison

[The archived counts](report_counts.json) include scan coverage, review events, the checkpoint revision and the overlap counts by footprint size. The paper points to the [`submission-v1` snapshot](https://github.com/tsherpa4142/Sherpa_DataSci_FinalProject/tree/submission-v1/docs) so readers can find that version of the SQL and counts after later scans. Git contains the aggregate results. The full database and model weights are stored separately.

[The spatial query](report_counts.sql) compares each exportable polygon with the Microsoft v2 footprints clipped to Ann Arbor. It measures area in UTM zone 17N and keeps the largest intersection over union (IoU) for each polygon. It counts matches separately from each side. A polygon touching another only along an edge has zero shared area.

| Inventory being counted | All polygons | Positive shared area | Best IoU ≥ 0.50 |
| --- | ---: | ---: | ---: |
| Project export | 21,644 | 19,402 (89.6%) | 12,380 (57.2%) |
| Microsoft reference | 27,587 | 18,636 (67.6%) | 12,371 (44.8%) |

Both inventories can miss the same roof. The table measures how often the two inventories agree. Estimating precision and recall would require independently traced roofs from the same image dates.

## Reproduce the paper

To compile the paper, install pdfLaTeX with IEEEtran, graphicx, amsmath and hyperref, then run this command from the repository root. It uses the US Letter conference layout and the checked-in figure. [Official IEEE conference template](https://conferences.ieeeauthorcenter.ieee.org/write-your-paper/authoring-tools-and-templates/)

```sh
bash scripts/dev/export_project_report_pdf.sh
```

To redraw the figure from the archived counts, use Python with Matplotlib installed. Then rebuild the paper.

```sh
python3 scripts/data/plot_report.py
```

To repeat the analysis on a populated local project database, start it with `npm run db:start` and run the read-only query below. Review or scan activity since the snapshot can change the counts. A fresh clone needs both detections and the Microsoft baseline to make this comparison meaningful.

```sh
psql -X -qAt -v ON_ERROR_STOP=1 -h "$PWD/.local-db/socket" -p 55492 \
  -d ann_arbor -f docs/report_counts.sql -o /tmp/ann-arbor-counts.json
diff -u docs/report_counts.json /tmp/ann-arbor-counts.json
```
