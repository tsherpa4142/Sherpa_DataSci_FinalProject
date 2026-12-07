/** Send requests to the review API with the configured area and reviewer headers. */

import { getReviewerId } from "./reviewerId";

const API_KEY = import.meta.env.VITE_REVIEW_API_KEY?.trim();

let currentArea = "ann_arbor";

/** Called once by AreaApp when a `/:areaSlug` route mounts (or switches). */
export function setApiArea(slug: string): void {
  currentArea = slug;
}

/** The area every apiFetch call currently carries — for the few callers (static
 * GeoJSON fallbacks under `/data/...`) that build a URL outside apiFetch itself. */
export function getApiArea(): string {
  return currentArea;
}

export function apiFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
): Promise<Response> {
  const headers = new Headers(init?.headers);
  headers.set("X-CV-Area", currentArea);
  headers.set("X-Reviewer", getReviewerId());
  if (API_KEY) headers.set("X-API-Key", API_KEY);
  const method = (init?.method || "GET").toUpperCase();
  const mutation =
    !["GET", "HEAD", "OPTIONS"].includes(method) &&
    !String(input).endsWith("/api/detections/import-check");
  const persistsSharedData =
    mutation && !/\/api\/(?:jobs(?:\/|\?|$)|paint(?:\?|$))/.test(String(input));
  const isLogin = String(input).endsWith("/api/auth/login");
  if (mutation && !isLogin) {
    connection.pending++;
    emitConnection();
  }
  return fetch(input, { ...init, headers })
    .then((response) => {
      if (response.status === 401 && !isLogin) {
        window.dispatchEvent(new Event("cv:auth-expired"));
        sessionStorage.removeItem("cv.session");
      }
      if (response.status === 503) connection.offline = true;
      else if (response.ok && String(input).includes("/api/health"))
        connection.offline = false;
      if (mutation && !isLogin) {
        if (response.ok) {
          if (persistsSharedData) connection.lastSaved = Date.now();
          connection.error = "";
        } else
          connection.error =
            response.status === 409
              ? "Conflict — refresh and inspect before retrying."
              : `Request failed (${response.status}); check the result before retrying.`;
      }
      emitConnection();
      return response;
    })
    .catch((error) => {
      if (init?.signal?.aborted || error?.name === "AbortError") throw error;
      connection.offline = true;
      if (mutation)
        connection.error =
          "Save could not be confirmed. Reconnect and check shared data.";
      emitConnection();
      throw error;
    })
    .finally(() => {
      if (mutation && !isLogin) {
        connection.pending--;
        emitConnection();
      }
    });
}

/** True when this build was given a key to send. */
export function hasApiKey(): boolean {
  return Boolean(API_KEY);
}

export const connection = {
  offline: false,
  pending: 0,
  lastSaved: 0,
  error: "",
};
function emitConnection() {
  window.dispatchEvent(new Event("cv:connection"));
}

const API_KEY_HINT =
  "API key required — set REVIEW_API_KEY in the repo-root .env (the Vite dev proxy injects it automatically).";

/**
 * Collapse multi-line database / libpq dumps into a short sidebar message.
 * Backend already sanitizes most cases; this is a second line of defense for
 * older API builds or errors that bypass connect().
 */
export function humanizeApiError(message: string): string {
  const text = (message || "").trim();
  if (!text) return text;
  const low = text.toLowerCase();
  if (
    low.includes("load failed") ||
    low.includes("failed to fetch") ||
    low.includes("networkerror") ||
    low.includes("network error")
  ) {
    return "Could not reach the review API. Keep npm run dev running so the API and SAM 3 stay up, then scan again.";
  }
  if (low.includes("password authentication failed")) {
    return (
      "Database password authentication failed. For local mode, run npm run db:start and npm run dev."
    );
  }
  if (low.includes("multiple connection attempts failed") || low.includes("connection failed:")) {
    return "Could not connect to the database. Run npm run db:start, then npm run dev.";
  }
  // Drop repeated libpq attempt blocks — keep the first meaningful line.
  const first =
    text
      .split(/\r?\n/)
      .map((l) => l.trim())
      .find(Boolean) || text;
  if (first.length > 280) return `${first.slice(0, 277)}…`;
  return first;
}

/** Parse a failed API response into a user-visible message. */
export async function readApiErrorMessage(
  res: Response,
  fallback = `Request failed (${res.status})`,
): Promise<string> {
  if (res.status === 401) {
    return sessionStorage.getItem("cv.session")
      ? "Your session expired. Sign in to the shared service and retry."
      : API_KEY_HINT;
  }
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return humanizeApiError(body.detail);
    if (body.detail != null)
      return humanizeApiError(JSON.stringify(body.detail));
  } catch {
    /* keep fallback */
  }
  return humanizeApiError(fallback);
}
