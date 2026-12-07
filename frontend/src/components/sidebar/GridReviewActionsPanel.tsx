/** Save automated, reviewer and community marks for the selected grid cell. */
import type { CommunityStatus, GridReviewState } from "../../lib/gridReviewApi";

/** Cell approval belongs beside the footprint edits used to inspect that cell. */
export default function GridReviewActionsPanel({
  activeId,
  status,
  communityStatus,
  busy,
  loading,
  loadError,
  actionError,
  onMarkComplete,
  onMarkAiReviewed,
  onFlagCommunity,
  onMarkCommunityReviewed,
  onClearCommunity,
}: {
  activeId: string | null;
  status: GridReviewState | null;
  communityStatus: CommunityStatus | null;
  busy: boolean;
  loading: boolean;
  loadError: string | null;
  actionError: string | null;
  onMarkComplete: () => void;
  onMarkAiReviewed: () => void;
  onFlagCommunity: () => void;
  onMarkCommunityReviewed: () => void;
  onClearCommunity: () => void;
}) {
  const disabled = !activeId || !status || busy || loading || Boolean(loadError);
  const communityNote =
    communityStatus === "flagged"
      ? "Marked for community review"
      : communityStatus === "reviewed"
        ? "Community reviewed"
        : null;

  return (
    <section className="card" aria-label="Section review actions">
      <div className="card-title">Section review</div>
      <p className="hint">
        {loading ? "Loading scanned cells…" : activeId ? `Selected cell: ${activeId}` : "Select a scanned cell on the map to review it."}
      </p>
      {communityNote && (
        <p className="hint" style={{ marginTop: 0 }} role="status">
          {communityNote}
        </p>
      )}
      {(loadError || actionError) && (
        <p className="hint" style={{ color: "var(--danger)" }} role="status" aria-live="polite">
          {loadError || actionError}
        </p>
      )}
      <div className="grid-review-actions">
        <button type="button" className="btn btn-ai-review"
          disabled={disabled || status === "ai_reviewed"}
          onClick={onMarkAiReviewed}>
          Mark automated review → purple
        </button>
        <button type="button" className="btn btn-confirm"
          disabled={disabled || status === "complete"}
          onClick={onMarkComplete}>
          {busy ? "Saving…" : status === "ai_reviewed" ? "Approve → green" : "Mark Section Complete"}
        </button>
        <button type="button" className="btn btn-community-flag"
          disabled={disabled || communityStatus === "flagged"}
          onClick={onFlagCommunity}>
          Mark for community review
        </button>
        <button type="button" className="btn btn-community-reviewed"
          disabled={disabled || communityStatus === "reviewed"}
          onClick={onMarkCommunityReviewed}>
          Mark community reviewed → light blue
        </button>
        <button type="button" className="btn btn-reset"
          disabled={disabled || !communityStatus}
          onClick={onClearCommunity}>
          Clear community mark
        </button>
      </div>
    </section>
  );
}
