/**
 * Stop must stop the map, not just the stream.
 *
 * When the agent defers a scan to the client, the run happens outside the SSE
 * response: aborting the stream alone left the scan running and then reported
 * its result back, starting a fresh agent turn the user had just cancelled.
 */
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AgentActions, AgentMapContext } from "./types";
import { useAgentChat } from "./useAgentChat";

function sse(events: string[]): Response {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const e of events) controller.enqueue(new TextEncoder().encode(e));
      controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

const mapContext = () => ({ areaSlug: "ann_arbor", queueLength: 0 }) as unknown as AgentMapContext;

function stubActions(scanAt: AgentActions["scanAt"]): AgentActions {
  const noop = vi.fn();
  return {
    scanAt,
    scanBbox: vi.fn(async () => ({ ok: true })),
    scanMultipleSquares: vi.fn(async () => ({ ok: true, totalPending: 0, completed: 0 })),
    eraseAt: vi.fn(async () => ({ ok: true })),
    eraseIds: vi.fn(async () => ({ ok: true })),
    confirmIds: vi.fn(async () => ({ ok: true })),
    mergeIds: vi.fn(async () => ({ ok: true })),
    setScanSquare: noop,
    addPlannedSquares: noop,
    flyTo: noop,
    flyToBbox: noop,
    focusDetection: noop,
    selectGridCell: noop,
    enableGridReview: noop,
    setMapTool: noop,
    toggleLayer: noop,
    refreshMap: vi.fn(async () => {}),
    switchToReviewTab: noop,
    switchToScanTab: noop,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("cancel during a deferred client scan", () => {
  it("aborts the scan and does not continue the agent turn", async () => {
    let scanSignal: AbortSignal | undefined;
    const scanAt = vi.fn(
      (_center: [number, number], _radiusM: number, opts?: { signal?: AbortSignal }) =>
        new Promise<{ ok: boolean; error?: string }>((resolve) => {
          scanSignal = opts?.signal;
          opts?.signal?.addEventListener("abort", () => resolve({ ok: false, error: "cancelled" }));
        })
    ) as unknown as AgentActions["scanAt"];

    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        calls.push(url);
        if (url.endsWith("/chat")) {
          return sse([
            'event: client_action\ndata: {"action":"run_scan","params":{"center":[42.25,-83.7],"radius_m":250}}\n\n',
            'event: awaiting_client\ndata: {"tool_call_id":"call_1","tool":"run_scan","session_id":"s1"}\n\n',
            'event: done\ndata: {"sessionId":"s1"}\n\n',
          ]);
        }
        return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
      })
    );

    const { result } = renderHook(() => useAgentChat(mapContext, stubActions(scanAt), undefined));

    let send: Promise<void> | undefined;
    await act(async () => {
      send = result.current.sendMessage("scan the current square");
    });
    await waitFor(() => expect(scanAt).toHaveBeenCalledTimes(1));

    await act(async () => {
      await result.current.cancel();
      await send;
    });

    expect(scanSignal?.aborted).toBe(true);
    expect(calls.some((u) => u.includes("/continue"))).toBe(false);
    expect(calls.some((u) => u.includes("/cancel/"))).toBe(true);
    expect(result.current.messages.map((m) => m.content)).toContain("Cancelled.");
  });
});
