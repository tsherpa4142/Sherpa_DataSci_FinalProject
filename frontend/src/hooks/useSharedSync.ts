/** Poll for edits from other reviewers and refresh the affected map layers. */

import { useEffect, useRef } from "react";
import { fetchSyncState, type SyncState } from "../lib/detectionsApi";

export const SHARED_SYNC_MS = 15_000;

type Applied = Promise<boolean | void> | boolean | void;

export interface UseSharedSyncDeps {
  /** Poll only while the API is reachable. */
  enabled: boolean;
  /** Refresh after establishing the baseline to close the desktop startup race. */
  initialRefresh?: boolean;
  onDetectionsChanged: () => Applied;
  onGridChanged: () => Applied;
}

export function useSharedSync(deps: UseSharedSyncDeps): void {
  const depsRef = useRef(deps);
  depsRef.current = deps;
  const seenRef = useRef<SyncState | null>(null);
  const { enabled, initialRefresh = false } = deps;

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    let inFlight = false;
    let timer: number | null = null;
    let initialDetections = initialRefresh;
    let initialGrid = initialRefresh;

    const poll = async () => {
      if (inFlight) return;
      inFlight = true;
      try {
        const next = await fetchSyncState();
        if (cancelled || !next) return;
        const seen = seenRef.current;
        if (!seen) {
          seenRef.current = next;
          if (!initialRefresh) return;
        }
        const baseline = seenRef.current!;
        const updated = { ...baseline };
        if (initialDetections || next.detections !== baseline.detections) {
          const applied = await depsRef.current.onDetectionsChanged();
          if (cancelled) return;
          if (applied !== false) {
            updated.detections = next.detections;
            initialDetections = false;
          }
        }
        if (initialGrid || next.grid !== baseline.grid) {
          const applied = await depsRef.current.onGridChanged();
          if (cancelled) return;
          if (applied !== false) {
            updated.grid = next.grid;
            initialGrid = false;
          }
        }
        if (!cancelled) seenRef.current = updated;
      } catch {
        // Keep the last baseline and retry. A transient refresh failure must
        // not stop synchronization for the rest of this review session.
      } finally {
        inFlight = false;
      }
    };

    const tick = async () => {
      if (cancelled) return;
      if (!document.hidden) await poll();
      if (cancelled) return;
      timer = window.setTimeout(() => void tick(), SHARED_SYNC_MS);
    };
    void tick();

    const onVisible = () => {
      if (!document.hidden) void poll();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    return () => {
      cancelled = true;
      if (timer != null) window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
    };
  }, [enabled, initialRefresh]);
}
