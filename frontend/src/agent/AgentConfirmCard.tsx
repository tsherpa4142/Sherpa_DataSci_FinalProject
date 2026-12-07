/** Displays an agent operation that is waiting for the reviewer to approve or reject it. */
import type { AgentConfirmation } from "./types";

export default function AgentConfirmCard({
  confirmation,
  busy,
  onApprove,
  onReject,
}: {
  confirmation: AgentConfirmation;
  busy: boolean;
  onApprove: () => void;
  onReject: () => void;
}) {
  return (
    <div className="agent-confirm-card" role="group" aria-label="Confirm agent action">
      <p className="agent-confirm-summary">{confirmation.summary}</p>
      {confirmation.impact && Object.keys(confirmation.impact).length > 0 && (
        <pre className="agent-confirm-impact">{JSON.stringify(confirmation.impact, null, 2)}</pre>
      )}
      <div className="agent-confirm-actions">
        <button type="button" className="mini-btn" disabled={busy} onClick={onReject}>
          Cancel
        </button>
        <button type="button" className="mini-btn danger" disabled={busy} onClick={onApprove}>
          Confirm
        </button>
      </div>
    </div>
  );
}
