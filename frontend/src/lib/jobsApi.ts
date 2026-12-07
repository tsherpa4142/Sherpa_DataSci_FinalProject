/** Submit background jobs and poll their status. */

import { API_BASE } from "../config";
import { apiFetch, humanizeApiError, readApiErrorMessage } from "./apiClient";

export type JobStatus = "queued" | "running" | "done" | "error" | "cancelled";

export interface JobSnapshot {
  job_id: string;
  kind: string;
  status: JobStatus;
  /** How many jobs are ahead of this one; null once it is no longer queued. */
  queue_position: number | null;
  elapsed_s?: number;
  result?: unknown;
  error?: string | null;
  progress?: {
    cell_id?: string;
    phase?: string;
    scanned_this_run?: number;
    failed_this_run?: number;
    error?: string;
  } | null;
}

export interface RunJobOptions<T> {
  /** Called on every poll so the UI can show progress. */
  onProgress?: (job: JobSnapshot) => void;
  /** Aborts polling; the job keeps running server-side unless also cancelled. */
  signal?: AbortSignal;
  /** Give up after this long. Generous: a large square legitimately takes minutes. */
  timeoutMs?: number;
  /** Narrow the untyped `result` payload. */
  parse?: (result: unknown) => T;
}

export interface JobOutcome<T> {
  ok: boolean;
  result: T | null;
  error?: string;
  /** The API lost this in-memory ticket, rather than the work returning a 404. */
  errorCode?: "job_missing";
  jobId?: string;
}

const FIRST_POLL_MS = 400;
const MAX_POLL_MS = 3_000;
// MPS tiled SAM 3 on a 500 m Ann Arbor cell has taken about 17 minutes.
// Stop waiting only after that, plus time spent queued behind another cell.
const DEFAULT_TIMEOUT_MS = 45 * 60 * 1000;

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    // A job can take hundreds of polls. Remove each delay's listener when it
    // finishes, so old timer closures do not accumulate on the same signal.
    const finish = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", finish);
      resolve();
    };
    const timer = setTimeout(finish, ms);
    signal?.addEventListener("abort", finish, { once: true });
  });
}

async function readError(res: Response): Promise<string> {
  return readApiErrorMessage(res);
}

/**
 * Submit work to a job endpoint and resolve once it finishes.
 *
 * @param path - Job endpoint under the API base, e.g. `/jobs/scan`.
 * @param body - JSON request body, identical to the synchronous endpoint's.
 * @returns `ok: true` with the parsed result, or `ok: false` with a message.
 *   Never throws — callers show `error` in the status line.
 */
export async function runJob<T = unknown>(
  path: string,
  body: unknown,
  opts: RunJobOptions<T> = {}
): Promise<JobOutcome<T>> {
  const { onProgress, signal, timeoutMs = DEFAULT_TIMEOUT_MS, parse } = opts;
  let jobId: string | undefined;

  try {
    const res = await apiFetch(`${API_BASE}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal,
    });
    if (!res.ok) return { ok: false, result: null, error: await readError(res) };

    const submitted = (await res.json()) as JobSnapshot;
    jobId = submitted.job_id;
    onProgress?.(submitted);
    if (submitted.status === "done") {
      return { ok: true, result: parse ? parse(submitted.result) : (submitted.result as T), jobId };
    }
    if (submitted.status === "error" || submitted.status === "cancelled") {
      return { ok: false, result: null, error: submitted.error || `${submitted.kind} ${submitted.status === "cancelled" ? "cancelled" : "failed"}`, jobId };
    }

    const deadline = Date.now() + timeoutMs;
    let delay = FIRST_POLL_MS;

    while (Date.now() < deadline) {
      if (signal?.aborted) return { ok: false, result: null, error: "cancelled", jobId };
      await sleep(delay, signal);
      if (signal?.aborted) return { ok: false, result: null, error: "cancelled", jobId };
      delay = Math.min(Math.round(delay * 1.6), MAX_POLL_MS);

      const poll = await apiFetch(`${API_BASE}/jobs/${jobId}`, { signal });
      if (!poll.ok) {
        const error = await readError(poll);
        if (poll.status === 404 && error.toLowerCase() === "unknown or expired job id") {
          return {
            ok: false, result: null, jobId, errorCode: "job_missing",
            error: "The review API restarted or the job expired. Try again.",
          };
        }
        return { ok: false, result: null, error, jobId };
      }

      const job = (await poll.json()) as JobSnapshot;
      onProgress?.(job);
      if (job.status === "done") {
        return { ok: true, result: parse ? parse(job.result) : (job.result as T), jobId };
      }
      if (job.status === "cancelled") {
        return { ok: false, result: null, error: `${job.kind} cancelled`, jobId };
      }
      if (job.status === "error") {
        return { ok: false, result: null, error: job.error || `${job.kind} failed`, jobId };
      }
    }
    return { ok: false, result: null, error: "timed out waiting for the job to finish", jobId };
  } catch (e) {
    if (signal?.aborted) return { ok: false, result: null, error: "cancelled", jobId };
    return { ok: false, result: null, error: humanizeApiError(String(e)), jobId };
  }
}

/** Ask the server to drop a job that has not started yet. */
export async function cancelJob(jobId: string): Promise<boolean> {
  try {
    const res = await apiFetch(`${API_BASE}/jobs/${jobId}`, { method: "DELETE" });
    return res.ok;
  } catch {
    return false;
  }
}

/** Recent jobs from GET `/api/jobs` (oldest first). */
export async function listJobs(limit = 25): Promise<JobSnapshot[]> {
  try {
    const res = await apiFetch(`${API_BASE}/jobs?limit=${limit}`);
    if (!res.ok) return [];
    const body = (await res.json()) as { jobs?: JobSnapshot[] };
    return body.jobs ?? [];
  } catch {
    return [];
  }
}

/** One-line description of where a job stands, for the scan status line. */
export function describeJob(job: JobSnapshot): string {
  if (job.status === "queued") {
    const ahead = job.queue_position ?? 0;
    return ahead > 0
      ? `Queued — ${ahead} scan${ahead === 1 ? "" : "s"} ahead of this one…`
      : "Queued — starting shortly…";
  }
  if (job.status === "running") {
    const secs = Math.round(job.elapsed_s ?? 0);
    return secs > 0 ? `Scanning… ${secs}s` : "Scanning…";
  }
  return "";
}
