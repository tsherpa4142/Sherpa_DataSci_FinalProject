/** Reads streaming chat events, runs client map tools, resumes the conversation, and handles cancellation. */
import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch, getApiArea, readApiErrorMessage } from "../lib/apiClient";
import { clearStoredChat, loadStoredChat, saveStoredChat } from "./agentStorage";
import type { AgentActions, AgentConfirmation, AgentMapContext, AgentMessage } from "./types";

const API_BASE = "/api/agent";

/** Tools that change map layers — only these should trigger a full layer refresh. */
const LAYER_MUTATING_TOOLS = new Set([
  "scan_area",
  "scan_multiple_squares",
  "scan_viewport",
  "erase_in_circle",
  "erase_detections",
  "confirm_detections",
  "merge_detections",
  "run_scan",
  "run_scan_multiple",
]);

export type AgentActivity = {
  id: string;
  tool: string;
  label: string;
  phase: "running" | "done" | "error";
  detail?: string;
};

export type ClientToolOutcome = {
  ok: boolean;
  count?: number;
  pending?: number;
  totalPending?: number;
  completed?: number;
  error?: string;
};

function parseSseChunk(buffer: string): { events: Array<{ event: string; data: string }>; rest: string } {
  const events: Array<{ event: string; data: string }> = [];
  const parts = buffer.split("\n\n");
  const rest = parts.pop() ?? "";
  for (const block of parts) {
    if (!block.trim()) continue;
    let event = "message";
    let data = "";
    for (const line of block.split("\n")) {
      if (line.startsWith("event: ")) event = line.slice(7);
      else if (line.startsWith("data: ")) data = line.slice(6);
    }
    if (data) events.push({ event, data });
  }
  return { events, rest };
}

function normalizeConfirmation(raw: Record<string, unknown>): AgentConfirmation {
  return {
    actionId: String(raw.action_id ?? raw.actionId ?? ""),
    tool: String(raw.tool ?? ""),
    summary: String(raw.summary ?? "Confirm this action?"),
    impact: (raw.impact as Record<string, unknown>) ?? undefined,
  };
}

const reviewToolLabels: Record<string, string> = {
  get_ai_building_flags: "Find flagged footprints",
  get_ai_duplicate_pairs: "Find possible duplicates",
  focus_ai_flag: "Go to flagged footprint",
};

function toolResultFailed(result: Record<string, unknown> | null | undefined): boolean {
  if (!result || typeof result !== "object") return false;
  if (result.ok === false) return true;
  return typeof result.error === "string" && result.error.length > 0;
}

function summarizeToolResult(payload: Record<string, unknown>): string {
  const result = (payload.result ?? payload) as Record<string, unknown>;
  if (!result || typeof result !== "object") return "";
  if (result.error) return `Tool error: ${String(result.error)}`;
  if (typeof result.count === "number") {
    const stats = result.stats as Record<string, unknown> | undefined;
    const queuePending = stats?.pending ?? result.pending;
    if (queuePending != null) {
      return `Scan finished — **${result.count}** new detection(s). Queue now has **${queuePending}** pending.`;
    }
    return `Scan finished — **${result.count}** new detection(s).`;
  }
  const nestedStats = (result.stats ?? null) as Record<string, unknown> | null;
  if (nestedStats && typeof nestedStats.pending === "number") {
    return (
      `**${nestedStats.pending}** pending` +
      (typeof nestedStats.confirmed === "number" ? `, **${nestedStats.confirmed}** confirmed` : "") +
      (typeof nestedStats.rejected === "number" ? `, **${nestedStats.rejected}** rejected` : "") +
      "."
    );
  }
  if (result.ok === false && result.error) {
    return `Scan failed: ${String(result.error)}`;
  }
  return "";
}

export function useAgentChat(
  getMapContext: () => AgentMapContext,
  actions: AgentActions,
  onRefresh?: () => void,
) {
  const areaSlug = getApiArea();
  const storedRef = useRef(loadStoredChat(areaSlug));
  const [sessionId, setSessionId] = useState(() => storedRef.current?.sessionId ?? crypto.randomUUID());
  const [messages, setMessages] = useState<AgentMessage[]>(() => storedRef.current?.messages ?? []);
  const [streamingText, setStreamingText] = useState("");
  const [progressText, setProgressText] = useState<string | null>(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [activity, setActivity] = useState<AgentActivity[]>([]);
  const [pendingConfirmation, setPendingConfirmation] = useState<AgentConfirmation | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const clientOutcomeRef = useRef<ClientToolOutcome | null>(null);
  const streamRafRef = useRef<number | null>(null);
  /**
   * Controller for a scan this panel asked the map to run. Aborting the SSE
   * stream alone left that scan running to completion, so Stop looked like it
   * did nothing until the scan finally landed and rewrote the queue.
   */
  const clientRunAbortRef = useRef<AbortController | null>(null);
  /** Set by cancel() so the deferred client turn is not reported back. */
  const cancelledRef = useRef(false);

  useEffect(() => {
    saveStoredChat(areaSlug, { sessionId, messages });
  }, [areaSlug, sessionId, messages]);

  const appendAssistant = useCallback((content: string) => {
    if (!content.trim()) return;
    setMessages((prev) => [
      ...prev,
      { id: crypto.randomUUID(), role: "assistant", content: content.trim(), timestamp: Date.now() },
    ]);
  }, []);

  const handleClientAction = useCallback(
    async (payload: Record<string, unknown>): Promise<ClientToolOutcome | null> => {
      const action = String(payload.action ?? "");
      const params = (payload.params ?? payload) as Record<string, unknown>;

      switch (action) {
        case "fly_to":
          actions.flyTo(Number(params.lat), Number(params.lng));
          return null;
        case "set_scan_square": {
          const center = params.center as [number, number];
          actions.setScanSquare(center, params.radius_m as number | undefined);
          return null;
        }
        case "add_planned_squares": {
          const squares = (params.squares ?? params.planned_squares) as
            | { center: [number, number]; radiusM?: number; radius_m?: number }[]
            | undefined;
          if (squares?.length) {
            actions.addPlannedSquares(
              squares.map((sq) => ({
                center: sq.center,
                radiusM: sq.radiusM ?? sq.radius_m ?? 250,
              })),
            );
          }
          return null;
        }
        case "select_grid_cell":
          actions.selectGridCell(String(params.cell_id ?? params.cellId));
          return null;
        case "enable_grid_review":
          actions.enableGridReview(Boolean(params.enabled));
          return null;
        case "set_map_tool":
          actions.setMapTool(params.tool as Parameters<AgentActions["setMapTool"]>[0]);
          return null;
        case "toggle_layer":
          actions.toggleLayer(
            params.layer as Parameters<AgentActions["toggleLayer"]>[0],
            Boolean(params.visible),
          );
          return null;
        case "focus_detection":
          actions.focusDetection(Number(params.id ?? params.detection_id));
          return null;
        case "switch_to_scan_tab":
          actions.switchToScanTab();
          return null;
        case "switch_to_review_tab":
          actions.switchToReviewTab();
          return null;
        case "run_scan": {
          const center = params.center as [number, number];
          const radiusM = Number(params.radius_m ?? 250);
          const model = String(params.model ?? "sam3");
          setProgressText("Starting scan on map…");
          const run = new AbortController();
          clientRunAbortRef.current = run;
          let res: Awaited<ReturnType<AgentActions["scanAt"]>>;
          try {
            res = await actions.scanAt(center, radiusM, {
              model,
              onStatus: (msg) => setProgressText(msg),
              signal: run.signal,
            });
          } finally {
            if (clientRunAbortRef.current === run) clientRunAbortRef.current = null;
          }
          setProgressText(null);
          onRefresh?.();
          if (!res.ok && res.error && !cancelledRef.current) {
            appendAssistant(`Scan failed: ${res.error}`);
          }
          return {
            ok: res.ok,
            count: res.pending,
            pending: res.pending,
            error: res.error,
          };
        }
        case "run_scan_multiple": {
          const squares = (params.squares as { center: [number, number]; radius_m?: number }[]) ?? [];
          setProgressText("Starting multi-square scan…");
          const run = new AbortController();
          clientRunAbortRef.current = run;
          let res: Awaited<ReturnType<AgentActions["scanMultipleSquares"]>>;
          try {
            res = await actions.scanMultipleSquares(
              squares.map((sq) => ({
                center: sq.center,
                radiusM: sq.radius_m ?? 250,
              })),
              (_cur, _tot, msg) => setProgressText(msg),
              { signal: run.signal },
            );
          } finally {
            if (clientRunAbortRef.current === run) clientRunAbortRef.current = null;
          }
          setProgressText(null);
          onRefresh?.();
          if (!res.ok && res.error && !cancelledRef.current) {
            appendAssistant(`Multi-scan failed: ${res.error}`);
          }
          return {
            ok: res.ok,
            count: res.totalPending,
            pending: res.totalPending,
            completed: res.completed,
            error: res.error,
          };
        }
        default:
          return null;
      }
    },
    [actions, appendAssistant, onRefresh],
  );

  const postContinue = useCallback(
    async (toolCallId: string, result: ClientToolOutcome, signal?: AbortSignal) => {
      const res = await apiFetch(`${API_BASE}/continue`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: sessionId,
          tool_call_id: toolCallId,
          map_context: getMapContext(),
          result,
        }),
        signal,
      });
      if (!res.ok) throw new Error(await readApiErrorMessage(res));
      return res;
    },
    [getMapContext, sessionId],
  );

  const consumeStream = useCallback(
    async (response: Response) => {
      const reader = response.body?.getReader();
      if (!reader) throw new Error("No response body");

      const decoder = new TextDecoder();
      let buffer = "";
      let assistantAccum = "";
      let fallbackReply = "";
      let awaitingClient: { tool_call_id: string } | null = null;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const { events, rest } = parseSseChunk(buffer);
        buffer = rest;

        for (const { event, data } of events) {
          const parsed = JSON.parse(data) as Record<string, unknown>;
          switch (event) {
            case "assistant_delta":
              assistantAccum += (parsed.text as string) ?? "";
              // Coalesce stream paints to one React update per animation frame.
              if (streamRafRef.current == null) {
                streamRafRef.current = requestAnimationFrame(() => {
                  streamRafRef.current = null;
                  setStreamingText(assistantAccum);
                });
              }
              break;
            case "tool_start":
              setActivity((prev) => [
                ...prev,
                {
                  id: crypto.randomUUID(),
                  tool: parsed.tool as string,
                  label: reviewToolLabels[String(parsed.tool)] ?? String(parsed.label ?? parsed.tool),
                  phase: "running",
                },
              ]);
              break;
            case "tool_progress":
              setActivity((prev) => {
                if (prev.length === 0) return prev;
                const last = prev[prev.length - 1];
                const { tool, detail, ...progress } = parsed;
                const message = typeof detail === "string" ? detail : JSON.stringify(progress);
                return [...prev.slice(0, -1), { ...last, detail: message }];
              });
              break;
            case "tool_result": {
              const result = (parsed.result ?? {}) as Record<string, unknown>;
              const failed = toolResultFailed(result) || parsed.ok === false;
              setActivity((prev) =>
                prev.map((a, i) =>
                  i === prev.length - 1
                    ? {
                        ...a,
                        phase: failed ? ("error" as const) : ("done" as const),
                        detail: failed
                          ? String(result.error ?? parsed.message ?? "failed")
                          : a.detail,
                      }
                    : a,
                ),
              );
              fallbackReply = summarizeToolResult(parsed);
              const toolName = String(parsed.tool ?? "");
              if (LAYER_MUTATING_TOOLS.has(toolName)) onRefresh?.();
              break;
            }
            case "client_action": {
              const outcome = await handleClientAction(parsed);
              if (outcome) clientOutcomeRef.current = outcome;
              break;
            }
            case "awaiting_client":
              awaitingClient = {
                tool_call_id: String(parsed.tool_call_id ?? ""),
              };
              break;
            case "confirmation_required":
              setPendingConfirmation(normalizeConfirmation(parsed.confirmation as Record<string, unknown>));
              break;
            case "error":
              appendAssistant(`Error: ${(parsed.message as string) ?? "Agent error"}`);
              setStreamingText("");
              break;
            case "done": {
              if (streamRafRef.current != null) {
                cancelAnimationFrame(streamRafRef.current);
                streamRafRef.current = null;
              }
              if (awaitingClient?.tool_call_id) {
                // Cancelled mid-tool: reporting the aborted scan back would make
                // the agent start a fresh turn the user just stopped.
                if (cancelledRef.current) {
                  clientOutcomeRef.current = null;
                  awaitingClient = null;
                  setStreamingText("");
                  return;
                }
                const outcome = clientOutcomeRef.current ?? { ok: false, error: "Client tool did not run" };
                clientOutcomeRef.current = null;
                const cont = await postContinue(awaitingClient.tool_call_id, outcome, abortRef.current?.signal);
                awaitingClient = null;
                await consumeStream(cont);
                return;
              }
              const content = assistantAccum.trim() || fallbackReply;
              if (content) appendAssistant(content);
              setStreamingText("");
              break;
            }
            default:
              break;
          }
        }
      }
    },
    [appendAssistant, handleClientAction, onRefresh, postContinue],
  );

  const sendMessage = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed || isStreaming) return;

      setMessages((prev) => [
        ...prev,
        { id: crypto.randomUUID(), role: "user", content: trimmed, timestamp: Date.now() },
      ]);
      setActivity([]);
      setPendingConfirmation(null);
      setIsStreaming(true);
      setStreamingText("");
      setProgressText("Working…");
      clientOutcomeRef.current = null;
      cancelledRef.current = false;

      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      try {
        const res = await apiFetch(`${API_BASE}/chat`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            session_id: sessionId,
            message: trimmed,
            map_context: getMapContext(),
          }),
          signal: controller.signal,
        });
        if (!res.ok) throw new Error(await readApiErrorMessage(res));
        await consumeStream(res);
      } catch (e) {
        if ((e as Error).name !== "AbortError") {
          appendAssistant(`Error: ${(e as Error).message}`);
        }
      } finally {
        setIsStreaming(false);
        setProgressText(null);
        abortRef.current = null;
      }
    },
    [appendAssistant, consumeStream, getMapContext, isStreaming, sessionId],
  );

  const cancel = useCallback(async () => {
    cancelledRef.current = true;
    abortRef.current?.abort();
    // Stop the map-side scan too, not just the stream that asked for it.
    clientRunAbortRef.current?.abort();
    await apiFetch(`${API_BASE}/cancel/${sessionId}`, { method: "POST" }).catch(() => {});
    setIsStreaming(false);
    setStreamingText("");
    setProgressText(null);
    appendAssistant("Cancelled.");
  }, [appendAssistant, sessionId]);

  const confirmAction = useCallback(
    async (actionId: string, approved: boolean) => {
      setIsStreaming(true);
      cancelledRef.current = false;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      try {
        const res = await apiFetch(`${API_BASE}/confirm/${actionId}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            approved,
            map_context: getMapContext(),
          }),
          signal: controller.signal,
        });
        if (!res.ok) throw new Error(await readApiErrorMessage(res));
        if (res.headers.get("content-type")?.includes("text/event-stream")) {
          clientOutcomeRef.current = null;
          await consumeStream(res);
        }
        setPendingConfirmation(null);
      } catch (e) {
        if ((e as Error).name !== "AbortError") {
          appendAssistant(`Confirmation failed: ${(e as Error).message}`);
        }
      } finally {
        setIsStreaming(false);
        if (abortRef.current === controller) abortRef.current = null;
      }
    },
    [appendAssistant, consumeStream, getMapContext],
  );

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      clientRunAbortRef.current?.abort();
      if (streamRafRef.current != null) {
        cancelAnimationFrame(streamRafRef.current);
        streamRafRef.current = null;
      }
    };
  }, []);

  const clearConversation = useCallback(() => {
    const newSessionId = crypto.randomUUID();
    setSessionId(newSessionId);
    setMessages([]);
    setStreamingText("");
    setProgressText(null);
    setActivity([]);
    setPendingConfirmation(null);
    clearStoredChat(areaSlug);
    apiFetch(`${API_BASE}/session/${sessionId}`, { method: "DELETE" }).catch(() => {});
  }, [areaSlug, sessionId]);

  return {
    sessionId,
    messages,
    streamingText,
    progressText,
    isStreaming,
    activity,
    pendingConfirmation,
    sendMessage,
    cancel,
    confirmAction,
    clearConversation,
  };
}

/** Exported for unit tests. */
export { parseSseChunk, normalizeConfirmation, summarizeToolResult };
