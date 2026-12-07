/** Display pending footprints and their review controls. */

import { useEffect, useState, type MutableRefObject } from "react";
import { SCAN_COLOR, STATUS_COLORS } from "../../config";
import {
  fetchDetectionHistory,
  type DetectionEventRow,
} from "../../lib/detectionsApi";
import { displayActor } from "../../lib/reviewerId";
import { visibleQueueRows } from "../../lib/reviewQueue";
import type { Decision, DecisionMap, QueueRow } from "../../types";
import ConfirmDialog from "../ConfirmDialog";

export interface ReviewQueuePanelProps {
  queue: QueueRow[];
  qIndex: number;
  decisions: DecisionMap;
  reviewedCount: number;
  /** At least one row still needs a decision — gates the batch buttons. */
  reviewActive: boolean;
  historyLength: number;
  /** Attached to the focused row so it scrolls into view. */
  focusedRowRef: MutableRefObject<HTMLDivElement | null>;
  focusRow: (i: number) => void;
  decideRow: (row: QueueRow, decision: Decision) => void;
  decideAllRemaining: (decision: Decision) => void;
  undo: () => void;
}

export default function ReviewQueuePanel({
  queue,
  qIndex,
  decisions,
  reviewedCount,
  reviewActive,
  historyLength,
  focusedRowRef,
  focusRow,
  decideRow,
  decideAllRemaining,
  undo,
}: ReviewQueuePanelProps) {
  // Batch decisions touch every remaining row at once and are the one action in
  // this panel a mis-click cannot be walked back from row by row.
  const [pendingBatch, setPendingBatch] = useState<Decision | null>(null);
  const [historyOpenId, setHistoryOpenId] = useState<number | null>(null);
  const [historyEvents, setHistoryEvents] = useState<DetectionEventRow[] | null>(null);
  const [historyBusy, setHistoryBusy] = useState(false);
  const [flashById, setFlashById] = useState<Record<number, Decision>>({});

  useEffect(() => {
    if (historyOpenId == null) {
      setHistoryEvents(null);
      return;
    }
    let cancelled = false;
    setHistoryBusy(true);
    void fetchDetectionHistory(historyOpenId).then((res) => {
      if (cancelled) return;
      setHistoryEvents(res?.events ?? []);
      setHistoryBusy(false);
    });
    return () => {
      cancelled = true;
    };
  }, [historyOpenId]);

  function flashAndDecide(row: QueueRow, decision: Decision) {
    setFlashById((prev) => ({ ...prev, [row.id]: decision }));
    window.setTimeout(() => {
      setFlashById((prev) => {
        const next = { ...prev };
        delete next[row.id];
        return next;
      });
    }, 450);
    decideRow(row, decision);
  }

  if (queue.length === 0) return null;

  const { rows, windowed } =
    queue.length > 0
      ? visibleQueueRows(queue, qIndex, decisions, false)
      : { rows: [] as QueueRow[], windowed: false };
  const remaining = queue.length - reviewedCount;

  return (
    <>
    {queue.length > 0 && (
    <section className="card accent">
      <div className="card-title">
        <span className="dot" style={{ background: SCAN_COLOR }} />
        Review unconfirmed
        <span className="hud">
          {reviewedCount} / {queue.length}
        </span>
      </div>

      <div
        className="progress-track"
        role="progressbar"
        aria-label="Review progress"
        aria-valuenow={reviewedCount}
        aria-valuemin={0}
        aria-valuemax={queue.length}
        aria-valuetext={`${reviewedCount} of ${queue.length} reviewed`}
      >
        <div
          className="progress-fill"
          style={{ width: `${queue.length ? (reviewedCount / queue.length) * 100 : 0}%` }}
        />
      </div>

      <div className="review-list">
        {windowed && (
          <div className="hint" style={{ margin: "0 0 8px" }}>
            Showing focused window of {rows.length} / {queue.length} rows (use Y/N/Space or
            click the map).
          </div>
        )}
        {rows.map((row) => {
          const i = queue.findIndex((r) => r.id === row.id);
          const decisionOf = decisions[row.id];
          const flash = flashById[row.id];
          const isFocused = i === qIndex && !decisionOf;
          const detail = [
            row.confidence != null ? `confidence ${row.confidence.toFixed(2)}` : null,
            row.area_m2 != null ? `${Math.round(row.area_m2)} square metres` : null,
          ]
            .filter(Boolean)
            .join(", ");
          return (
            <div key={row.id}>
              <div
                ref={isFocused ? focusedRowRef : undefined}
                className={`review-row${isFocused ? " focused" : ""}${decisionOf ? " done" : ""}${
                  flash === "confirmed" ? " flash-ok" : flash === "rejected" ? " flash-no" : ""
                }`}
              >
                {/* A real button so the row can be reached and activated without a
                    mouse; the ✓/✕ stay siblings rather than nested controls. */}
                <button
                  type="button"
                  className="review-row-select"
                  aria-current={isFocused ? "true" : undefined}
                  aria-label={`Building ${row.id}${detail ? `, ${detail}` : ""}${
                    decisionOf ? `, ${decisionOf}` : ""
                  }`}
                  onClick={() => focusRow(i)}
                >
                  <span
                    className="swatch"
                    style={{ background: decisionOf ? STATUS_COLORS[decisionOf] : SCAN_COLOR }}
                  />
                  <span className="meta">
                    #{row.id}
                    {row.confidence != null && ` · ${row.confidence.toFixed(2)}`}
                    {row.area_m2 != null && ` · ${Math.round(row.area_m2)} m²`}
                  </span>
                </button>
                <span className="row-btns">
                  <button
                    type="button"
                    className="mini-btn"
                    title="Audit history"
                    aria-label={`History for building ${row.id}`}
                    aria-expanded={historyOpenId === row.id}
                    onClick={() =>
                      setHistoryOpenId((cur) => (cur === row.id ? null : row.id))
                    }
                  >
                    H
                  </button>
                  {decisionOf ? (
                    <span className="row-decision" style={{ color: STATUS_COLORS[decisionOf] }}>
                      {decisionOf === "confirmed" ? "✓" : "✕"}
                    </span>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="mini-btn ok"
                        title="Accept"
                        aria-label={`Accept building ${row.id}`}
                        onClick={() => flashAndDecide(row, "confirmed")}
                      >
                        ✓
                      </button>
                      <button
                        type="button"
                        className="mini-btn no"
                        title="Reject"
                        aria-label={`Reject building ${row.id}`}
                        onClick={() => flashAndDecide(row, "rejected")}
                      >
                        ✕
                      </button>
                    </>
                  )}
                </span>
              </div>
              {historyOpenId === row.id && (
                <div className="review-history-drawer" role="region" aria-label={`History for #${row.id}`}>
                  {historyBusy && (
                    <p className="hint">
                      <span className="loading-pulse inline" aria-hidden="true" />
                      Loading history…
                    </p>
                  )}
                  {!historyBusy && historyEvents && historyEvents.length === 0 && (
                    <p className="hint">No events yet for this detection.</p>
                  )}
                  {!historyBusy &&
                    historyEvents?.map((ev) => (
                      <div key={ev.id} className="hint" style={{ margin: "4px 0" }}>
                        {ev.created_at ? new Date(ev.created_at).toLocaleString() : "?"} ·{" "}
                        <strong>{ev.action}</strong>{" "}
                        {ev.from_status ?? "—"}→{ev.to_status ?? "—"} · {displayActor(ev.actor)}
                        {ev.reason ? ` · ${ev.reason}` : ""}
                      </div>
                    ))}
                </div>
              )}
            </div>
          );
        })}
      </div>

      <div className="btn-row">
        <button
          type="button"
          className="btn btn-confirm"
          disabled={!reviewActive}
          onClick={() => setPendingBatch("confirmed")}
        >
          Accept all
        </button>
        <button
          type="button"
          className="btn btn-reject"
          disabled={!reviewActive}
          onClick={() => setPendingBatch("rejected")}
        >
          Reject all
        </button>
      </div>

      {historyLength > 0 && (
        <button type="button" className="btn-link" onClick={undo}>
          ↩ Undo last decision
        </button>
      )}

      <ConfirmDialog
        open={pendingBatch !== null}
        title={pendingBatch === "rejected" ? "Reject every remaining building?" : "Accept every remaining building?"}
        body={
          `This applies to all ${remaining.toLocaleString()} undecided ${
            remaining === 1 ? "building" : "buildings"
          } in the queue at once. Undo reverses the whole batch, but only until you scan again.`
        }
        confirmLabel={pendingBatch === "rejected" ? "Reject all" : "Accept all"}
        destructive={pendingBatch === "rejected"}
        onCancel={() => setPendingBatch(null)}
        onConfirm={() => {
          const decision = pendingBatch;
          setPendingBatch(null);
          if (decision) decideAllRemaining(decision);
        }}
      />
    </section>
    )}
    </>
  );
}
