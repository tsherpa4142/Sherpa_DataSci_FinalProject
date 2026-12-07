"""Draw the paper's footprint comparison from the archived PostGIS counts."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

DOCS = Path(__file__).resolve().parents[2] / "docs"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", type=Path, default=DOCS / "report_counts.json")
    parser.add_argument("--output", type=Path, default=DOCS / "footprint_agreement.pdf")
    args = parser.parse_args()
    bands = json.loads(args.counts.read_text())["baseline_by_area"]
    if [r["lower_m2"] for r in bands] != [0, 50, 150, 500]:
        raise ValueError("Expected four footprint area groups starting at 0, 50, 150 and 500 m².")

    plt.rcParams.update({"font.family": "serif", "font.size": 8, "pdf.fonttype": 42})
    fig, ax = plt.subplots(figsize=(3.45, 2.0))
    for y, row in enumerate(bands):
        broad = 100 * row["overlapping"] / row["total"]
        strict = 100 * row["iou_50"] / row["total"]
        ax.plot([strict, broad], [y, y], color="0.70", linewidth=1.2, zorder=2)
        ax.plot(strict, y, "o", color="#183e59", markersize=5,
                label="IoU ≥ 0.50" if y == 0 else None)
        ax.plot(broad, y, "s", markerfacecolor="white", markeredgecolor="#183e59",
                markersize=4.5, label="Any area overlap" if y == 0 else None)

    labels = ["<50", "50–<150", "150–<500", "≥500"]
    ax.set_yticks(range(len(bands)), [f"{label} m²" for label in labels])
    ax.set_ylim(len(bands) - 0.6, -0.45)
    ax.set_xlim(-2, 102)
    ax.set_xticks([0, 25, 50, 75, 100])
    ax.set_xlabel("Share of Microsoft footprints in area group (%)")
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="0.88", linewidth=0.6)
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.tick_params(axis="y", length=0)
    ax.legend(loc="lower center", bbox_to_anchor=(0.48, 1.0), ncol=2,
              frameon=False, handletextpad=0.2, columnspacing=1.1)
    fig.subplots_adjust(left=0.24, right=0.95, top=0.80, bottom=0.27)
    fig.savefig(args.output, metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)


if __name__ == "__main__":
    main()
