import { useState } from "react";
import { apiFetch, readApiErrorMessage } from "../../lib/apiClient";

type Result = { detections: { label?: string; confidence?: number; bbox?: number[] }[] };

export default function EntrancePanel() {
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);
  async function run() {
    if (!file || running) return;
    setError("");
    setResult(null);
    if (file.size > 10 * 1024 * 1024) { setError("Choose an image smaller than 10 MB."); return; }
    setRunning(true);
    try {
      const response = await apiFetch("/api/entrances/detect", {
        method: "POST", headers: { "Content-Type": file.type }, body: file,
      });
      if (!response.ok) { setError(await readApiErrorMessage(response)); return; }
      setResult(await response.json() as Result);
    } catch {
      setError("The entrance detector could not be reached.");
    } finally {
      setRunning(false);
    }
  }
  return (
    <details className="card">
      <summary>Detect entrances in a street-level image</summary>
      <label>Street-level image<input type="file" accept="image/jpeg,image/png,image/webp" disabled={running} onChange={(e) => {
        setFile(e.target.files?.[0] ?? null); setResult(null); setError("");
      }} /></label>
      <button type="button" className="btn" disabled={!file || running} onClick={() => void run()}>
        {running ? "Detecting…" : "Detect entrances"}
      </button>
      {error && <p role="alert">{error}</p>}
      {result && <p role="status">{result.detections.length} possible entrances detected. Review the results before relying on them.</p>}
      {result && result.detections.length > 0 && <ol>{result.detections.map((detection, i) =>
        <li key={i}>{detection.label || "Entrance"}{typeof detection.confidence === "number" && " · " + Math.round(detection.confidence * 100) + "%"}
          {detection.bbox?.length === 4 && " · pixels " + detection.bbox.map(Math.round).join(", ")}</li>)}</ol>}
    </details>
  );
}
