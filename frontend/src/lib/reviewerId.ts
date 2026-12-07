/** Keep the local reviewer label used in the X-Reviewer request header. */

export const AUTOMATED_REVIEWERS = ["codex", "agent"];

export function displayActor(actor: string) {
  return AUTOMATED_REVIEWERS.includes(actor) ? "Automated review" : actor;
}

const STORAGE_KEY = "cv-reviewer-id";

/** Current reviewer id (defaults to "human"). */
export function getReviewerId(): string {
  try {
    const v = localStorage.getItem(STORAGE_KEY)?.trim();
    if (v) return v.slice(0, 120);
  } catch {
    /* private mode / SSR */
  }
  return "human";
}

/** Persist a reviewer display name for subsequent API calls. */
export function setReviewerId(name: string): void {
  const cleaned = name.trim().slice(0, 120) || "human";
  try {
    localStorage.setItem(STORAGE_KEY, cleaned);
  } catch {
    /* ignore */
  }
}
