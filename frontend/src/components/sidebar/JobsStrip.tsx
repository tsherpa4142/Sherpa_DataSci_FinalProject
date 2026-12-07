/**
 * Compact strip of active scan/paint jobs with cancel for queued work.
 */

import { useCallback, useEffect, useState } from "react";
import {
  cancelJob,
  describeJob,
  listJobs,
  type JobSnapshot,
} from "../../lib/jobsApi";

const ACTIVE = new Set(["queued", "running"]);

export default function JobsStrip() {
  const [jobs, setJobs] = useState<JobSnapshot[]>([]);
  const [busyId, setBusyId] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const all = await listJobs(25);
    setJobs(all.filter((j) => ACTIVE.has(j.status)));
  }, []);

  useEffect(() => {
    void refresh();
    const id = window.setInterval(() => void refresh(), 2000);
    return () => window.clearInterval(id);
  }, [refresh]);

  if (jobs.length === 0) return null;

  return (
    <section className="card jobs-strip" aria-label="Background jobs">
      <div className="card-title">Jobs</div>
      <ul className="jobs-list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
        {jobs.map((job) => (
          <li
            key={job.job_id}
            className="jobs-row"
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              marginBottom: 6,
              fontSize: 12,
            }}
          >
            <span className="hint" style={{ margin: 0, flex: 1 }}>
              <strong>{job.kind}</strong> — {describeJob(job) || job.status}
            </span>
            {job.status === "queued" && (
              <button
                type="button"
                className="mini-btn"
                disabled={busyId === job.job_id}
                onClick={() => {
                  setBusyId(job.job_id);
                  void cancelJob(job.job_id).finally(() => {
                    setBusyId(null);
                    void refresh();
                  });
                }}
              >
                Cancel
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
