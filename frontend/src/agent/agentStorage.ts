/** Saves and restores the chat session identifier in browser storage. */
import type { AgentMessage } from "./types";

const PREFIX = "cv-agent-chat";

export function storageKey(areaSlug: string): string {
  return `${PREFIX}:${areaSlug}`;
}

export type StoredAgentChat = {
  sessionId: string;
  messages: AgentMessage[];
};

export function loadStoredChat(areaSlug: string): StoredAgentChat | null {
  try {
    const raw = localStorage.getItem(storageKey(areaSlug));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as StoredAgentChat;
    if (!parsed.sessionId || !Array.isArray(parsed.messages)) return null;
    return parsed;
  } catch {
    return null;
  }
}

export function saveStoredChat(areaSlug: string, data: StoredAgentChat): void {
  try {
    localStorage.setItem(storageKey(areaSlug), JSON.stringify(data));
  } catch {
    /* quota or private mode */
  }
}

export function clearStoredChat(areaSlug: string): void {
  try {
    localStorage.removeItem(storageKey(areaSlug));
  } catch {
    /* ignore */
  }
}
