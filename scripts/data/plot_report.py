"""Draw the report's archived scan figures and simulated overlap curves."""
import argparse
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import PatchCollection
from matplotlib.colors import Normalize
from matplotlib.patches import PathPatch
from matplotlib.path import Path as PlotPath
from matplotlib.ticker import MaxNLocator, MultipleLocator
from pyproj import Transformer
from shapely.affinity import translate
from shapely.geometry import box, shape
from shapely.geometry.polygon import orient
from shapely.ops import transform

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
BOUNDARY = ROOT / "frontend" / "public" / "city-boundary.geojson"
BLUE = "#255779"
METADATA = {"CreationDate": None, "ModDate": None}


def city_boundary():
    """Project the checked-in city boundary to the same meter grid as the scan."""
    data = json.loads(BOUNDARY.read_text())
    features = data["features"] if data["type"] == "FeatureCollection" else [data]
    geometry = features[0]["geometry"]
    project = Transformer.from_crs(4326, 32617, always_xy=True).transform
    return transform(project, shape(geometry))


def draw_grid(data, output):
    """Draw clipped cells with a color scale based on retained polygon counts."""
    city = city_boundary()
    cells = data["cells"]
    side = data["grid"]["size_m"]
    west, south, east, north = city.bounds
    patches, values = [], []
    for row in cells:
        x, y = row["west_m"], row["south_m"]
        clipped = city.intersection(box(x, y, x + side, y + side))
        parts = clipped.geoms if hasattr(clipped, "geoms") else (clipped,)
        for part in parts:
            if part.geom_type == "Polygon" and part.area > 0:
                polygon = orient(part)
                rings = (polygon.exterior, *polygon.interiors)
                outline = PlotPath.make_compound_path(*(PlotPath(ring.coords, closed=True) for ring in rings))
                patches.append(PathPatch(outline))
                values.append(row["exportable"])

    fig, ax = plt.subplots(figsize=(3.45, 3.3), layout="constrained")
    upper = max(50, 50 * ceil(max(values) / 50))
    layer = PatchCollection(patches, cmap="Blues", norm=Normalize(0, upper),
                            edgecolor="#83919b", linewidth=0.3)
    layer.set_array(values)
    ax.add_collection(layer)
    ax.set(xlim=(west - 100, east + 100), ylim=(south - 100, north + 100), aspect="equal")
    ax.set_axis_off()
    x0, y0 = west + 490, south + 230
    ax.plot([x0, x0 + 1000], [y0, y0], color="#172c38", linewidth=1.4)
    ax.text(x0 + 500, y0 + 340, "1 km", ha="center", va="bottom")
    ax.annotate("N", xy=(east - 300, north - 220), xytext=(east - 300, north - 1100), ha="center",
                va="top", arrowprops={"arrowstyle": "->", "linewidth": 0.8})
    fig.colorbar(layer, ax=ax, orientation="horizontal", ticks=[i * upper / 4 for i in range(5)],
                 fraction=0.08, pad=0.03, label="Exportable polygons per cell")
    fig.savefig(output / "scan_grid.pdf", metadata=METADATA)
    plt.close(fig)


def draw_progress(data, output):
    """Plot cumulative database completions against elapsed job time."""
    start = datetime.fromisoformat(data["grid"]["first_start"])
    completions = sorted(datetime.fromisoformat(row["completed_at"])
                         for row in data["cells"] if row["completed_at"])
    elapsed = [(point - start).total_seconds() / 60 for point in completions]
    fig, ax = plt.subplots(figsize=(3.45, 2.1), layout="constrained")
    ax.step([0, *elapsed], range(len(elapsed) + 1), where="post", color=BLUE, linewidth=1.5)
    ax.scatter([elapsed[-1]], [len(elapsed)], s=12, color=BLUE)
    ax.set(xlabel="Minutes since earliest recorded start", ylabel="Completed cells",
           xlim=(0, max(1, elapsed[-1]) * 1.05), ylim=(0, len(elapsed) * 1.08))
    ax.xaxis.set_major_locator(MultipleLocator(30))
    ax.yaxis.set_major_locator(MultipleLocator(100))
    ax.grid(axis="y", color="#dce4e8")
    ax.spines[["top", "right"]].set_visible(False)
    fig.savefig(output / "scan_progress.pdf", metadata=METADATA)
    plt.close(fig)


def draw_areas(data, output):
    """Plot the number of exportable geometries in each measured area band."""
    bands = data["area_groups"]
    labels = ["<50", "50 to <150", "150 to <500", "≥500"]
    counts = [band["total"] for band in bands]
    fig, ax = plt.subplots(figsize=(3.45, 2.05), layout="constrained")
    bars = ax.barh(labels, counts, color=BLUE, height=0.53)
    ax.bar_label(bars, labels=[f"{count:,}" for count in counts], padding=3)
    ax.invert_yaxis()
    ax.set(xlabel="Exportable polygons", ylabel="Polygon area (m²)", xlim=(0, max(counts) * 1.23))
    ax.xaxis.set_major_locator(MaxNLocator(nbins=4, integer=True))
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#dce4e8")
    ax.spines[["top", "right"]].set_visible(False)
    fig.savefig(output / "footprint_areas.pdf", metadata=METADATA)
    plt.close(fig)


def draw_offset_simulation(output):
    """Measure overlap between identical squares after horizontal shifts."""
    offsets = [step / 4 for step in range(25)]
    styles = [(5, "#95451f", ":"), (10, BLUE, "--"), (20, "#2e714e", "-")]
    fig, ax = plt.subplots(figsize=(3.45, 1.96), layout="constrained")
    for side, color, pattern in styles:
        square = box(0, 0, side, side)
        overlap = []
        for offset in offsets:
            shifted = translate(square, xoff=offset)
            shared_area = square.intersection(shifted).area
            overlap.append(shared_area / (2 * square.area - shared_area))
        ax.plot(offsets, overlap, color=color, linestyle=pattern, linewidth=1.55, label=f"{side ** 2} m²")
    ax.axhline(0.50, color="#606870", linestyle="-.", linewidth=0.8)
    ax.text(0.22, 0.52, "IoU 0.50", color="#4a5259", fontsize=7)
    ax.set(xlabel="Horizontal shift (m)", ylabel="Intersection over union", xlim=(0, 6), ylim=(0, 1.05))
    ax.xaxis.set_major_locator(MultipleLocator(1))
    ax.yaxis.set_major_locator(MultipleLocator(0.25))
    ax.grid(axis="y", color="#dce4e8")
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(loc="upper right", frameon=True, borderpad=0.2, labelspacing=0.25, ncol=3, columnspacing=0.7)
    fig.savefig(output / "offset_simulation.pdf", metadata=METADATA)
    plt.close(fig)


def main():
    """Read the archived scan counts and generate all four report figures."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", type=Path, default=DOCS / "report_counts.json")
    parser.add_argument("--output-dir", type=Path, default=DOCS)
    args = parser.parse_args()
    data = json.loads(args.counts.read_text())
    args.output_dir.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.family": "serif", "font.size": 8, "pdf.fonttype": 42})
    draw_grid(data, args.output_dir)
    draw_progress(data, args.output_dir)
    draw_areas(data, args.output_dir)
    draw_offset_simulation(args.output_dir)


if __name__ == "__main__":
    main()
