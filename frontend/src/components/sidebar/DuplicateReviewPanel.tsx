import { useState } from "react";
import type { BBox } from "../../lib/layerScope";
import { apiFetch, readApiErrorMessage } from "../../lib/apiClient";

interface DuplicatePair {
  left_id: number;
  right_id: number;
  lat: number;
  lng: number;
  iou: number;
}

export default function DuplicateReviewPanel({ view, onChoose }: {
  view: () => BBox | null;
  onChoose: (pair: DuplicatePair) => void;
}) {
  const [pairs, setPairs] = useState<DuplicatePair[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function findPairs() {
    const bounds = view();
    if (!bounds || busy) return;
    setError("");
    setPairs(null);
    setBusy(true);
    try {
      const url = "/api/qa/duplicate-pairs?bbox=" + encodeURIComponent(bounds.join(","));
      const response = await apiFetch(url);
      if (!response.ok) { setError(await readApiErrorMessage(response)); return; }
      setPairs(await response.json() as DuplicatePair[]);
    } catch {
      setError("Duplicate search unavailable.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="card">
      <h2 className="card-title">Duplicate footprints</h2>
      <button type="button" className="btn" onClick={() => void findPairs()} disabled={busy}>
        {busy ? "Checking overlap…" : "Find overlaps in view"}
      </button>
      {error && <p role="alert">{error}</p>}
      {pairs?.length === 0 && <p className="hint">No overlapping pairs met the threshold.</p>}
      {pairs?.map((pair) => <button key={pair.left_id + "-" + pair.right_id} type="button" className="btn-link" onClick={() => onChoose(pair)}>
        #{pair.left_id} + #{pair.right_id} · {Math.round(pair.iou * 100)}% overlap
      </button>)}
    </section>
  );
}
