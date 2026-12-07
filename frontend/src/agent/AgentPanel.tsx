/** Connects the chat display to the latest map context and available map actions. */
import { useCallback, useRef, useState } from "react";
import { buildAgentMapContext, type AgentContextSource } from "./agentContext";
import { useAgentActionsContext } from "./AgentActionsProvider";
import AgentActivityFeed from "./AgentActivityFeed";
import AgentInput from "./AgentInput";
import AgentMessageList from "./AgentMessageList";
import { useAgentChat } from "./useAgentChat";

export default function AgentPanel({
  contextSource,
  onCollapse,
  onRefresh,
}: {
  contextSource: AgentContextSource;
  onCollapse: () => void;
  onRefresh: () => void;
}) {
  const actions = useAgentActionsContext();
  const contextRef = useRef(contextSource);
  contextRef.current = contextSource;

  const getMapContext = useCallback(
    () => buildAgentMapContext(contextRef.current),
    [],
  );

  const chat = useAgentChat(getMapContext, actions, onRefresh);
  const [activityCollapsed, setActivityCollapsed] = useState(false);

  return (
    <aside className="agent-panel" aria-label="Map assistant">
      <header className="agent-header">
        <h2>Map assistant</h2>
        <div className="agent-header-actions">
          <button
            type="button"
            className="mini-btn"
            title="Clear conversation"
            onClick={chat.clearConversation}
            disabled={chat.isStreaming}
          >
            Clear
          </button>
          <button type="button" className="sidebar-hide-btn" title="Hide map assistant" onClick={onCollapse}>
            ›
          </button>
        </div>
      </header>

      <AgentActivityFeed
        activity={chat.activity}
        collapsed={activityCollapsed}
        onToggle={() => setActivityCollapsed((v) => !v)}
      />

      <AgentMessageList
        messages={chat.messages}
        streamingText={chat.streamingText}
        progressText={chat.progressText}
        pendingConfirmation={chat.pendingConfirmation}
        isStreaming={chat.isStreaming}
        onConfirm={(id) => void chat.confirmAction(id, true)}
        onReject={(id) => void chat.confirmAction(id, false)}
        onSuggest={(text) => void chat.sendMessage(text)}
      />

      {chat.isStreaming && chat.activity.length > 0 && (
        <div className="agent-status-strip is-streaming" role="status">
          <span className="loading-pulse inline" aria-hidden="true" />
          {chat.activity[chat.activity.length - 1]?.label ?? "Working…"}
        </div>
      )}

      <AgentInput
        disabled={Boolean(chat.pendingConfirmation)}
        isStreaming={chat.isStreaming}
        onSend={(text) => void chat.sendMessage(text)}
        onStop={() => void chat.cancel()}
      />
    </aside>
  );
}
