/** Edit, merge or reject the selected footprints. */

import { useState } from "react";
import ConfirmDialog from "../ConfirmDialog";

export interface EditFootprintsPanelProps {
  mergeIds: number[];
  canMerge: boolean;
  status: string | null;
  merging: boolean;
  onMerge: () => void;
  onDelete: () => void;
  onClear: () => void;
}

export default function EditFootprintsPanel({
  mergeIds,
  canMerge,
  status,
  merging,
  onMerge,
  onDelete,
  onClear,
}: EditFootprintsPanelProps) {
  // Delete rejects the whole selection at once — the one action here that
  // removes work rather than reshaping it.
  const [confirmDelete, setConfirmDelete] = useState(false);

  return (
    <section className="card accent">
      <div className="card-title">
        <span className="dot" style={{ background: "#ffffff" }} />
        Edit footprints
      </div>
      <p className="hint">
        Shift+click to add/remove, or use the Circle tool to select a cluster.
        Shift while releasing the circle adds. Merge needs 2+ of the same status.
      </p>
      <div className="sel-meta">
        {mergeIds.length > 0
          ? `Selected: ${mergeIds.map((id) => `#${id}`).join(", ")}`
          : "Click a building on the map to start editing."}
        {status && ` · ${status}`}
      </div>
      <div className="btn-row">
        <button
          className="btn btn-confirm"
          disabled={!canMerge || merging}
          onClick={() => void onMerge()}
        >
          {merging ? "Working…" : mergeIds.length < 2 ? "Select 2+ to merge" : `Merge ${mergeIds.length} into one`}
        </button>
        <button
          type="button"
          className="btn btn-reject"
          disabled={merging || mergeIds.length === 0}
          onClick={() => setConfirmDelete(true)}
        >
          Delete
        </button>
      </div>
      <button type="button" className="btn btn-reset" style={{ marginTop: 8 }} disabled={merging || mergeIds.length === 0} onClick={onClear}>
        Clear selection
      </button>

      <ConfirmDialog
        open={confirmDelete}
        title={`Delete ${mergeIds.length} selected ${mergeIds.length === 1 ? "footprint" : "footprints"}?`}
        body={`${mergeIds.map((id) => `#${id}`).join(", ")} will be rejected and removed from the map. The rejection is recorded, so each one can be restored individually later.`}
        confirmLabel="Delete"
        destructive
        onCancel={() => setConfirmDelete(false)}
        onConfirm={() => {
          setConfirmDelete(false);
          onDelete();
        }}
      />
    </section>
  );
}
