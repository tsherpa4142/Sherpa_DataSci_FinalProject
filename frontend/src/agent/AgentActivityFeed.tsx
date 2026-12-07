/** Displays the agent action history and lets readers collapse it. */
import type { AgentActivity } from "./useAgentChat";

export default function AgentActivityFeed({
  activity,
  collapsed,
  onToggle,
}: {
  activity: AgentActivity[];
  collapsed: boolean;
  onToggle: () => void;
}) {
  if (activity.length === 0) return null;

  return (
    <div className="agent-activity">
      <button type="button" className="agent-activity-toggle" onClick={onToggle}>
        Activity {collapsed ? "▸" : "▾"} ({activity.length})
      </button>
      {!collapsed && (
        <ul className="agent-activity-list">
          {activity.map((step) => (
            <li key={step.id} className={`agent-activity-step ${step.phase}`}>
              <span className="agent-activity-icon" aria-hidden="true">
                {step.phase === "done" ? "✓" : step.phase === "error" ? "✗" : "→"}
              </span>
              <span>{step.label}</span>
              {step.detail && <span className="agent-activity-detail">{step.detail}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
