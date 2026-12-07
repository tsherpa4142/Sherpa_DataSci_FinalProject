import { Toggle } from "./LayersExportPanel";
import type { useCityLayers } from "../../hooks/useCityLayers";

export default function StudyLayersPanel({ layers }: { layers: ReturnType<typeof useCityLayers> }) {
  const progress = layers.progress;
  const size = progress?.size_m;
  return (
    <section className="card">
      <h2 className="card-title">City scan cells</h2>
      {progress?.total ? (
        <>
          <progress aria-label="Percent of Ann Arbor city cells scanned" max={100} value={progress.percent} style={{ width: "100%" }} />
          <p className="hint">{progress.scanned.toLocaleString()} of {progress.total.toLocaleString()} cells scanned ({progress.percent}%).</p>
          {progress.failed > 0 && <p className="hint">{progress.failed} cells can be retried.</p>}
        </>
      ) : <p className="hint">No city grid is available yet.</p>}
      <Toggle label={size ? `Scan grid (${size} × ${size} m)` : "Scan grid"} color="#c4b5fd" checked={layers.showGrid} onChange={layers.setShowGrid} />
      <button className="btn-link" type="button" onClick={layers.refresh}>Refresh city coverage</button>
    </section>
  );
}
