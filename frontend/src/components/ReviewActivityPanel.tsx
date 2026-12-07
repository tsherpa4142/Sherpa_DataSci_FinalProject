/** Shared reviewer activity: live newest page, reviewer filters, and older pages. */
import { useCallback, useEffect, useRef, useState } from "react";
import { AUTOMATED_REVIEWERS, displayActor } from "../lib/reviewerId";
import {
  fetchReviewActivity,
  type ReviewActivityCursor,
  type ReviewActivityEvent,
} from "../lib/detectionsApi";

const ACTIONS: Record<string, string> = {
  confirm: "Confirmed building",
  reject: "Rejected building",
  restore: "Restored building",
  erase: "Erased building",
  erase_undo: "Undid erase",
  manual_insert: "Added building",
  scan_insert: "Scan added building",
  merge_target: "Merged buildings",
  merge_absorbed: "Merged into another building",
  revalidate_reject: "Filtered building",
  section_pending: "Reopened section",
  section_complete: "Approved section → green",
  section_ai_reviewed: "Automated section review → purple",
  community_flagged: "Flagged for community review → yellow",
  community_reviewed: "Community reviewed → light blue",
  paint_later_queued: "Queued Paint later pin",
  paint_later_done: "Paint later completed",
  paint_later_failed: "Paint later failed",
};

const reviewerGroups = new Map([
  ["Automated review", AUTOMATED_REVIEWERS],
  ["Momi", ["Momi", "human", "unknown"]],
]);

function reviewerLabel(actor: string) {
  if (actor === "human" || actor === "unknown") return "Momi";
  return displayActor(actor);
}

export default function ReviewActivityPanel({ reviewerName }: { reviewerName: string }) {
  const [actor, setActor] = useState("");
  const [reviewers, setReviewers] = useState<string[]>([]);
  const [events, setEvents] = useState<ReviewActivityEvent[]>([]);
  const [cursor, setCursor] = useState<ReviewActivityCursor | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [live, setLive] = useState(true);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const requestRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const busyRef = useRef(false);

  const load = useCallback(async (older?: ReviewActivityCursor) => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const request = ++requestRef.current;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const aliases = reviewerGroups.get(actor);
      const result = await fetchReviewActivity({
        actor: aliases ? undefined : actor,
        actors: aliases,
        cursor: older, signal: controller.signal,
      });
      if (controller.signal.aborted || request !== requestRef.current) return;
      if (!result.ok) {
        setError(result.error);
        return;
      }
      setEvents((previous) => {
        if (!older) return result.page.events;
        const seen = new Set(previous.map((event) => event.id));
        return [...previous, ...result.page.events.filter((event) => !seen.has(event.id))];
      });
      setReviewers(result.page.reviewers);
      setCursor(result.page.next_cursor);
      setUpdatedAt(new Date());
    } finally {
      if (request === requestRef.current) {
        busyRef.current = false;
        setBusy(false);
      }
    }
  }, [actor]);

  useEffect(() => {
    setEvents([]);
    setCursor(null);
    setUpdatedAt(null);
    void load();
    return () => {
      ++requestRef.current;
      abortRef.current?.abort();
    };
  }, [load]);

  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => {
      if (!busyRef.current && document.visibilityState === "visible") void load();
    }, 15_000);
    return () => window.clearInterval(timer);
  }, [live, load]);

  const choices = Array.from(new Set([...reviewers, reviewerName].map(reviewerLabel))).sort((a, b) => a.localeCompare(b));

  return (
    <section aria-labelledby="activity" aria-busy={busy}>
      <h2 id="activity">Review Activity <span className="db-count-badge">{events.length} shown</span></h2>
      <div className="db-activity-toolbar">
        <label>
          Reviewer
          <select aria-label="Activity reviewer" value={actor} onChange={(event) => {
            setLive(true);
            setActor(event.target.value);
          }}>
            <option value="">All reviewers</option>
            {choices.map((name) => <option key={name} value={name}>
              {reviewerLabel(name)}{name === reviewerName ? " · you" : ""}
            </option>)}
          </select>
        </label>
        <button type="button" className="db-download-btn" disabled={busy} onClick={() => {
          setLive(true);
          void load();
        }}>Refresh latest</button>
        <span className="hint" role="status">
          {busy ? "Loading activity…" : live ? "Live · checks every 15 seconds" : "Browsing older activity · live paused"}
          {updatedAt && ` · checked ${updatedAt.toLocaleTimeString()}`}
        </span>
      </div>
      <details className="db-activity-notes"><summary>What this includes</summary>
        <p className="hint">Building history and latest section, community, and Paint later records. Legacy entries saved as human or without a name display as Momi; original audit labels are preserved. Removed marks and deleted pins are not retained here, and pin authors were not recorded.</p>
      </details>
      {error && <p className="db-empty-hint" role="alert">Could not refresh activity: {error}</p>}
      {!busy && !error && events.length === 0 && (
        <p className="db-empty-hint">{actor ? `No saved activity for ${reviewerLabel(actor)}.` : "No saved review activity yet."}</p>
      )}
      {events.length > 0 && <div className="db-preview-wrap">
        <table className="db-preview-table" aria-label="Shared review activity">
          <thead><tr><th>When</th><th>Reviewer</th><th>Change</th><th>Item</th><th>Record</th><th>Details</th></tr></thead>
          <tbody>{events.map((event) => <tr key={event.id}>
            <td><time dateTime={event.created_at}>{new Date(event.created_at).toLocaleString()}</time></td>
            <td title={AUTOMATED_REVIEWERS.includes(event.actor) ? "Automated review" : `Saved reviewer label: ${event.actor}`}>{reviewerLabel(event.actor)}</td>
            <td>{ACTIONS[event.action] ?? event.action.replace(/_/g, " ")}</td>
            <td>{event.kind === "building" ? "Building" : event.kind === "section" ? "Section" : "Paint pin"} #{event.subject_id}</td>
            <td>{event.record_type === "history" ? "History" : "Latest saved state"}</td>
            <td>{event.reason || [event.from_status, event.to_status].filter(Boolean).join(" → ")}</td>
          </tr>)}</tbody>
        </table>
      </div>}
      {cursor && <button type="button" className="db-download-btn" disabled={busy} onClick={() => {
        setLive(false);
        void load(cursor);
      }}>Load older activity</button>}
    </section>
  );
}
