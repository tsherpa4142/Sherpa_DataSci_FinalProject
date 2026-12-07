/** Handles typed chat requests, suggested prompts, sending, and stopping a response. */
import { useCallback, useState } from "react";

export default function AgentInput({
  disabled,
  isStreaming,
  onSend,
  onStop,
}: {
  disabled?: boolean;
  isStreaming: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
}) {
  const [text, setText] = useState("");

  const submit = useCallback(() => {
    const trimmed = text.trim();
    if (!trimmed) return;
    onSend(trimmed);
    setText("");
  }, [text, onSend]);

  return (
    <div className="agent-input-wrap">
      <textarea
        className="agent-input"
        rows={3}
        placeholder="Ask the agent to scan, review, or navigate the map…"
        value={text}
        disabled={disabled || isStreaming}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            submit();
          }
        }}
      />
      <div className="agent-input-actions">
        {isStreaming ? (
          <button type="button" className="mini-btn danger" onClick={onStop}>
            Stop
          </button>
        ) : (
          <button type="button" className="mini-btn primary" disabled={disabled || !text.trim()} onClick={submit}>
            Send
          </button>
        )}
      </div>
    </div>
  );
}
