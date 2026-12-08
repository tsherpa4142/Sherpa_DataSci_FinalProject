/** Show the portion of Ann Arbor covered by saved scans. */

import type { DetectionStats } from "../../lib/detectionsApi";

export interface CoveragePanelProps {
  stats: DetectionStats | null;
  /** Ask the server for the full (non-light) stats, including coverage. */
  onRefresh: () => void;
  refreshing: boolean;
}

function num(n: number | null | undefined): string {
  return n == null ? "—" : n.toLocaleString();
}

export default function CoveragePanel({ stats, onRefresh, refreshing }: CoveragePanelProps) {
  const pct = stats?.pct_scanned ?? null;
  const unmatched = stats?.candidate_missing;

  return (
    <section className="card">
      <div className="card-title">
        Coverage
        <span className="hud">{pct == null ? "—" : `${pct.toFixed(1)}%`}</span>
      </div>

      <div
        className="progress-track"
        role="progressbar"
        aria-label="Percent of the city area scanned"
        aria-valuenow={pct ?? undefined}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuetext={pct == null ? "not yet calculated" : `${pct.toFixed(1)} percent scanned`}
      >
        <div className="progress-fill" style={{ width: `${pct ?? 0}%` }} />
      </div>

      <dl className="stat-grid">
        <div>
          <dt>Confirmed</dt>
          <dd>{num(stats?.confirmed)}</dd>
        </div>
        <div>
          <dt>Pending</dt>
          <dd>{num(stats?.pending)}</dd>
        </div>
        <div>
          <dt>Rejected</dt>
          <dd>{num(stats?.rejected)}</dd>
        </div>
        <div>
          <dt>Scans run</dt>
          <dd>{num(stats?.scans)}</dd>
        </div>
      </dl>

      {unmatched != null && (
        <p className="hint" style={{ margin: "10px 0 0" }}>
          <strong>{num(unmatched)}</strong> confirmed outlines have no match in the reference layer.
        </p>
      )}

      {stats?.light !== false && (
        <button
          type="button"
          className="btn-link"
          disabled={refreshing}
          onClick={onRefresh}
          style={{ marginTop: 6 }}
        >
          {refreshing ? "Calculating…" : "Recalculate coverage"}
        </button>
      )}
    </section>
  );
}
