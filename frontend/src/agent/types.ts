/** Shared types for scan jobs, map tools and review records. */

import type { MapTool } from "../types";

/** Snapshot of map/app state sent with each agent message. */
export interface AgentMapContext {
  areaSlug: string;
  mapTool: MapTool;
  scanCenter: [number, number] | null;
  scanRadiusM: number;
  plannedSquares: { center: [number, number]; radiusM: number }[];
  activeScanSquare: { center: [number, number]; radiusM: number } | null;
  selectedDetectionIds: number[];
  focusedDetectionId: number | null;
  viewportBbox: [number, number, number, number] | null;
  gridActiveCellId: string | null;
  gridReviewEnabled: boolean;
  layerVisibility: { scan: boolean; confirmed: boolean; grid: boolean };
  queueLength: number;
  busy: boolean;
  stats: {
    pending: number;
    confirmed: number;
    rejected: number;
    pctScanned: number;
  } | null;
}

export type AgentMessageRole = "user" | "assistant";

export interface AgentMessage {
  id: string;
  role: AgentMessageRole;
  content: string;
  timestamp: number;
}

export type AgentActivityStatus = "pending" | "running" | "done" | "error";

export interface AgentActivityStep {
  id: string;
  label: string;
  status: AgentActivityStatus;
  detail?: string;
}

export interface AgentConfirmation {
  actionId: string;
  tool: string;
  summary: string;
  impact?: Record<string, unknown>;
}

export type AgentSSEEvent =
  | { type: "assistant_delta"; text: string }
  | { type: "tool_planned"; tool: string; input: unknown }
  | { type: "tool_start"; tool: string; label: string }
  | { type: "tool_progress"; tool: string; phase: string; detail?: string; progress?: number }
  | { type: "tool_result"; tool: string; result: unknown }
  | { type: "client_action"; action: string; params: Record<string, unknown>; tool_call_id?: string }
  | { type: "awaiting_client"; tool_call_id: string; tool: string; session_id: string }
  | { type: "confirmation_required"; confirmation: AgentConfirmation }
  | { type: "error"; message: string }
  | { type: "done"; sessionId: string };

/** Imperative actions the agent can trigger in the UI. */
export interface AgentActions {
  /**
   * `signal` lets the chat panel's Stop button abort a scan it started: without
   * it, cancelling only closed the SSE stream while the scan kept running.
   */
  scanAt: (
    center: [number, number],
    radiusM: number,
    opts?: {
      model?: string;
      autoConfirm?: boolean;
      onStatus?: (msg: string) => void;
      signal?: AbortSignal;
    }
  ) => Promise<{ ok: boolean; pending?: number; error?: string }>;
  scanBbox: (
    bbox: [number, number, number, number],
    center: [number, number] | null,
    radiusM: number | null,
    opts?: { model?: string; onStatus?: (msg: string) => void; signal?: AbortSignal }
  ) => Promise<{ ok: boolean; pending?: number; error?: string }>;
  scanMultipleSquares: (
    squares: { center: [number, number]; radiusM: number }[],
    onProgress?: (current: number, total: number, msg: string) => void,
    opts?: { signal?: AbortSignal }
  ) => Promise<{ ok: boolean; totalPending: number; completed: number; error?: string }>;
  eraseAt: (
    center: [number, number],
    radiusM: number
  ) => Promise<{ ok: boolean; erased?: number; error?: string }>;
  eraseIds: (ids: number[]) => Promise<{ ok: boolean; error?: string }>;
  confirmIds: (ids: number[]) => Promise<{ ok: boolean; error?: string }>;
  mergeIds: (ids: number[]) => Promise<{ ok: boolean; error?: string }>;
  setScanSquare: (center: [number, number], radiusM?: number) => void;
  addPlannedSquares: (squares: { center: [number, number]; radiusM: number }[]) => void;
  flyTo: (lat: number, lng: number) => void;
  flyToBbox: (bbox: [number, number, number, number]) => void;
  focusDetection: (id: number) => void;
  selectGridCell: (cellId: string) => void;
  enableGridReview: (enabled: boolean) => void;
  setMapTool: (tool: MapTool) => void;
  toggleLayer: (layer: "scan" | "confirmed" | "grid", visible: boolean) => void;
  refreshMap: () => Promise<void>;
  switchToReviewTab: () => void;
  switchToScanTab: () => void;
}
