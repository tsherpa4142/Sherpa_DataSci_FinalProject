/** Shows conversation messages, streaming text, and pending action confirmations. */
import { useEffect, useRef } from "react";
import { renderAgentMarkdown } from "./agentMarkdown";
import { SUGGESTED_PROMPTS } from "./suggestedPrompts";
import type { AgentMessage } from "./types";
import AgentConfirmCard from "./AgentConfirmCard";
import type { AgentConfirmation } from "./types";

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
  );
}

export default function AgentMessageList({
  messages,
  streamingText,
  progressText,
  pendingConfirmation,
  isStreaming,
  onConfirm,
  onReject,
  onSuggest,
}: {
  messages: AgentMessage[];
  streamingText: string;
  progressText: string | null;
  pendingConfirmation: AgentConfirmation | null;
  isStreaming: boolean;
  onConfirm: (actionId: string) => void;
  onReject: (actionId: string) => void;
  onSuggest?: (text: string) => void;
}) {
  const bottomRef = useRef<HTMLDivElement>(null);
  const scrollerRef = useRef<HTMLDivElement>(null);
  const stickToBottomRef = useRef(true);

  useEffect(() => {
    const el = scrollerRef.current;
    if (!el) return;
    const onScroll = () => {
      const remaining = el.scrollHeight - el.scrollTop - el.clientHeight;
      stickToBottomRef.current = remaining < 80;
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => el.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    if (!stickToBottomRef.current) return;
    const scroller = scrollerRef.current;
    if (!scroller) return;
    // A streamed answer can update several times per second. Repeated smooth
    // scroll animations compete with typing and make the whole side panel feel
    // sluggish, so only animate when a completed message is added.
    const isLiveUpdate = Boolean(streamingText || progressText || isStreaming);
    scroller.scrollTo({
      top: scroller.scrollHeight,
      behavior: prefersReducedMotion() || isLiveUpdate ? "auto" : "smooth",
    });
  }, [messages, streamingText, progressText, pendingConfirmation, isStreaming]);

  const hasContent =
    messages.length > 0 ||
    Boolean(streamingText) ||
    Boolean(progressText) ||
    Boolean(pendingConfirmation);

  return (
    <div
      ref={scrollerRef}
      className="agent-messages"
      role="log"
      aria-live="polite"
      aria-relevant="additions"
    >
      {!hasContent && (
        <div className="agent-empty empty-state">
          <p className="empty-state-title agent-empty-title">Map assistant</p>
          <p className="empty-state-hint agent-empty-hint">
            Ask to scan an area, review a footprint or go to a location.
          </p>
          {onSuggest && (
            <div className="agent-suggestions">
              {SUGGESTED_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  type="button"
                  className="agent-suggestion-chip"
                  onClick={() => onSuggest(prompt)}
                >
                  {prompt}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {messages.map((m) => (
        <div key={m.id} className={`agent-turn ${m.role} fade-rise`}>
          <div className="agent-turn-label">{m.role === "user" ? "You" : "Agent"}</div>
          {m.role === "assistant" ? (
            <div
              className={`agent-bubble assistant`}
              dangerouslySetInnerHTML={{ __html: renderAgentMarkdown(m.content) }}
            />
          ) : (
            <div className={`agent-bubble user`}>{m.content}</div>
          )}
        </div>
      ))}

      {progressText && (
        <div className="agent-turn assistant">
          <div className="agent-turn-label">Agent</div>
          <div className="agent-bubble assistant progress">
            <span className="loading-pulse inline" aria-hidden="true" />
            {progressText}
          </div>
        </div>
      )}

      {streamingText && (
        <div className="agent-turn assistant">
          <div className="agent-turn-label">Agent</div>
          <div
            className="agent-bubble assistant streaming"
            dangerouslySetInnerHTML={{ __html: renderAgentMarkdown(streamingText) }}
          />
        </div>
      )}

      {pendingConfirmation && (
        <AgentConfirmCard
          confirmation={pendingConfirmation}
          busy={isStreaming}
          onApprove={() => onConfirm(pendingConfirmation.actionId)}
          onReject={() => onReject(pendingConfirmation.actionId)}
        />
      )}

      <div ref={bottomRef} className="agent-messages-anchor" aria-hidden="true" />
    </div>
  );
}
