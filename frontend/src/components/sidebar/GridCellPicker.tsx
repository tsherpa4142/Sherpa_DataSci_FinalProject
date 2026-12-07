/** Jumps to a saved grid cell using its row/column identifier. */
import { useState } from "react";

/** Jump to a named review cell so saved purple work is easy to revisit. */
export default function GridCellPicker({ busy, onFocus }: {
  busy: boolean;
  onFocus: (cellId: string) => boolean;
}) {
  const [cellId, setCellId] = useState("");
  const [error, setError] = useState("");
  return <form className="grid-cell-picker" onSubmit={(event) => {
    event.preventDefault();
    const id = cellId.trim().toLowerCase();
    setError(onFocus(id) ? "" : "Cell not found in the scanned review grid.");
  }}>
    <label className="hint">Go to review cell
      <input value={cellId} onChange={(event) => { setCellId(event.target.value); setError(""); }}
        placeholder="r32c21" disabled={busy} aria-label="Review cell ID" />
    </label>
    <button type="submit" className="btn btn-reset" disabled={busy || !cellId.trim()}>Go to cell</button>
    {error && <p className="hint" role="status">{error}</p>}
  </form>;
}
