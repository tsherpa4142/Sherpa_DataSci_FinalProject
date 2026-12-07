import { describe, expect, it } from "vitest";
import { renderAgentMarkdown } from "./agentMarkdown";
import { storageKey, saveStoredChat, loadStoredChat, clearStoredChat } from "./agentStorage";
import { buildAgentMapContext } from "./agentContext";
import { normalizeConfirmation, parseSseChunk, summarizeToolResult } from "./useAgentChat";

describe("buildAgentMapContext", () => {
  it("maps review state into agent payload", () => {
    const ctx = buildAgentMapContext({
      mapTool: "single",
      scanCenter: [42.25, -83.7],
      scanRadius: 250,
      plannedCircles: [{ id: 1, center: [42.35, -83.8], radius: 200 }],
      activeScanCircle: null,
      mergeIds: [42],
      focusedDetectionId: 7,
      viewportBbox: [-83.8, 42.15, -83.7, 42.35],
      gridActiveCellId: "cell-1",
      gridReviewEnabled: true,
      showScan: true,
      showConfirmed: false,
      showGridWithBuildings: true,
      queueLength: 3,
      busy: false,
      detStats: {
        pending: 5,
        confirmed: 10,
        rejected: 2,
        total: 17,
        candidate_missing: null,
        pct_scanned: 55,
        scans: 3,
      },
    });

    expect(ctx.scanRadiusM).toBe(250);
    expect(ctx.selectedDetectionIds).toEqual([42]);
    expect(ctx.focusedDetectionId).toBe(7);
    expect(ctx.stats?.pending).toBe(5);
    expect(ctx.layerVisibility.scan).toBe(true);
    expect(ctx.layerVisibility.confirmed).toBe(false);
  });

  it("keeps stats null when the API never returned counts", () => {
    const ctx = buildAgentMapContext({
      mapTool: "single",
      scanCenter: [42.25, -83.7],
      scanRadius: 250,
      plannedCircles: [],
      activeScanCircle: null,
      mergeIds: [],
      focusedDetectionId: null,
      viewportBbox: null,
      gridActiveCellId: null,
      gridReviewEnabled: false,
      showScan: false,
      showConfirmed: false,
      showGridWithBuildings: false,
      queueLength: 0,
      busy: false,
      detStats: null,
    });
    expect(ctx.stats).toBeNull();
  });
});

describe("parseSseChunk", () => {
  it("parses complete SSE events and keeps remainder", () => {
    const input =
      'event: assistant_delta\ndata: {"text":"Hi"}\n\n' +
      'event: done\ndata: {"sessionId":"abc"}\n\n' +
      "event: tool_start\n";
    const { events, rest } = parseSseChunk(input);
    expect(events).toHaveLength(2);
    expect(events[0].event).toBe("assistant_delta");
    expect(JSON.parse(events[0].data).text).toBe("Hi");
    expect(rest).toContain("tool_start");
  });

  it("parses awaiting_client event", () => {
    const input = 'event: awaiting_client\ndata: {"tool_call_id":"c1","tool":"scan_area"}\n\n';
    const { events } = parseSseChunk(input);
    expect(events[0].event).toBe("awaiting_client");
    expect(JSON.parse(events[0].data).tool_call_id).toBe("c1");
  });
});

describe("normalizeConfirmation", () => {
  it("accepts snake_case backend fields", () => {
    const c = normalizeConfirmation({
      action_id: "act-1",
      tool: "erase_in_circle",
      summary: "Reject 12 structures",
      impact: { erased: 12 },
    });
    expect(c.actionId).toBe("act-1");
    expect(c.summary).toContain("12");
  });
});

describe("summarizeToolResult", () => {
  it("formats scan counts with stats", () => {
    const text = summarizeToolResult({
      result: { ok: true, count: 2, stats: { pending: 7 } },
    });
    expect(text).toContain("2");
    expect(text).toContain("7");
  });

  it("formats get_detection_stats pending counts", () => {
    const text = summarizeToolResult({
      tool: "get_detection_stats",
      result: { stats: { pending: 12, confirmed: 40, rejected: 3 } },
    });
    expect(text).toContain("12");
    expect(text).toContain("40");
  });

  it("surfaces tool errors", () => {
    const text = summarizeToolResult({
      result: { error: "connection refused" },
    });
    expect(text).toContain("connection refused");
  });
});

describe("renderAgentMarkdown", () => {
  it("renders bold and code", () => {
    const html = renderAgentMarkdown("Found **2** at `42.25, -83.7`");
    expect(html).toContain("<strong>2</strong>");
    expect(html).toContain("<code>42.25, -83.7</code>");
  });
});

describe("agentStorage", () => {
  it("round-trips chat in localStorage when available", () => {
    if (typeof localStorage === "undefined" || !localStorage.setItem) {
      return;
    }
    const key = storageKey("test-area");
    clearStoredChat("test-area");
    saveStoredChat("test-area", {
      sessionId: "sess-1",
      messages: [{ id: "m1", role: "user", content: "hi", timestamp: 1 }],
    });
    const loaded = loadStoredChat("test-area");
    expect(loaded?.sessionId).toBe("sess-1");
    expect(loaded?.messages).toHaveLength(1);
    clearStoredChat("test-area");
    expect(localStorage.getItem(key)).toBeNull();
  });
});
