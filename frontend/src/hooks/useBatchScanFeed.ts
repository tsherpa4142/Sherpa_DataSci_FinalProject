/** Poll for progress and new footprints during a batch scan. */

import { useCallback, useEffect, useRef, useState } from "react";
import type { FeatureCollection } from "geojson";
import { AREAS, DEFAULT_AREA } from "../areas";
import { getApiArea } from "../lib/apiClient";

/** Current area's batch-scan status/overlay paths — re-read per call since a
 * poll tick can outlive a single render, though in practice AreaApp remounts
 * this hook's owner (App) whenever the area actually changes. */
function currentLayers() {
  return (AREAS[getApiArea()] ?? AREAS[DEFAULT_AREA]).layers;
}

export interface BatchScanActiveCell {
  cell_id: string;
  lat: number;
  lng: number;
  radius_m: number;
  status?: string;
  index?: number;
  of?: number;
}

export interface BatchScanLive {
  running: boolean;
  message?: string;
  new_confirmed?: number;
  new_pending?: number;
  done_ok?: number;
  targets_total?: number;
  active?: BatchScanActiveCell | null;
}

export interface UseBatchScanFeedDeps {
  /** New confirmed rows landed — reload confirmed layer + stats. */
  onConfirmedChanged: () => Promise<void | boolean> | void;
  /** New pending rows landed — re-seed the review queue (keeping verdicts). */
  onPendingChanged: () => Promise<void | boolean> | void;
  /** Progress text for the sidebar status line. */
  onMessage: (msg: string) => void;
  /** Move the camera to the cell being scanned. Only called when opted in. */
  onFollowActiveCell: (lat: number, lng: number) => void;
  /** Opt in to camera following. Off by default so review focus keeps the map. */
  followActiveCell: boolean;
}

const POLL_ACTIVE_MS = 2_500;
const POLL_IDLE_MS = 20_000;

export interface UseBatchScanFeedResult {
  live: BatchScanLive | null;
  /** Cells the batch scanner has finished, for the persistent green overlay. */
  doneCells: FeatureCollection | null;
}

export function useBatchScanFeed(deps: UseBatchScanFeedDeps): UseBatchScanFeedResult {
  const [live, setLive] = useState<BatchScanLive | null>(null);
  const [doneCells, setDoneCells] = useState<FeatureCollection | null>(null);

  const depsRef = useRef(deps);
  depsRef.current = deps;

  // Last values we have already reacted to. `null` means "first observation" —
  // we record the baseline without triggering a refresh, so opening the app
  // mid-scan does not immediately refetch everything.
  const seenConfirmedRef = useRef<number | null>(null);
  const seenPendingRef = useRef<number | null>(null);
  const seenDoneRef = useRef<number | null>(null);
  const seenActiveRef = useRef<string | null>(null);

  // Read inside the polling loop without re-creating it on every status update.
  const liveRunningRef = useRef(false);
  liveRunningRef.current = Boolean(live?.running || live?.active);
  const doneCellsEmptyRef = useRef(true);
  doneCellsEmptyRef.current = !doneCells || doneCells.features.length === 0;

  const loadDoneCells = useCallback(async () => {
    try {
      const res = await fetch(currentLayers().confirmedCellsScanDone, { cache: "no-cache" });
      if (!res.ok) return;
      const fc = (await res.json()) as FeatureCollection;
      if (fc?.features) setDoneCells(fc);
    } catch {
      /* file may not exist until the first batch run */
    }
  }, []);

  /** One-time load so overnight progress is visible immediately on open. */
  useEffect(() => {
    void loadDoneCells();
  }, [loadDoneCells]);

  useEffect(() => {
    let cancelled = false;
    let timer: number | null = null;

    const poll = async () => {
      try {
        const res = await fetch(currentLayers().confirmedCellsScanLive, { cache: "no-cache" });
        if (!res.ok || cancelled) return;
        const next = (await res.json()) as BatchScanLive;
        if (cancelled) return;
        setLive(next);

        if (next.message && (next.running || next.active)) {
          depsRef.current.onMessage(next.message);
        }

        // Only re-download the overlay when another cell actually completed.
        const doneOk = next.done_ok ?? 0;
        if (seenDoneRef.current === null) {
          seenDoneRef.current = doneOk;
          if (doneOk > 0 && doneCellsEmptyRef.current) await loadDoneCells();
        } else if (doneOk !== seenDoneRef.current) {
          seenDoneRef.current = doneOk;
          await loadDoneCells();
        }

        const nConf = next.new_confirmed ?? 0;
        const nPend = next.new_pending ?? 0;
        const confChanged =
          seenConfirmedRef.current !== null && nConf !== seenConfirmedRef.current;
        const pendChanged =
          seenPendingRef.current !== null && nPend !== seenPendingRef.current;
        seenConfirmedRef.current = nConf;
        seenPendingRef.current = nPend;
        if (confChanged) await depsRef.current.onConfirmedChanged();
        if (pendChanged) await depsRef.current.onPendingChanged();

        const activeId = next.active?.cell_id ?? null;
        if (
          depsRef.current.followActiveCell &&
          activeId &&
          next.active &&
          Number.isFinite(next.active.lat) &&
          Number.isFinite(next.active.lng) &&
          activeId !== seenActiveRef.current
        ) {
          seenActiveRef.current = activeId;
          depsRef.current.onFollowActiveCell(next.active.lat, next.active.lng);
        }
        if (!next.running && !next.active) seenActiveRef.current = null;
      } catch {
        /* offline, or the status file has not been written yet */
      }
    };

    const tick = async () => {
      if (cancelled) return;
      // A hidden tab cannot show progress; skip the work entirely.
      if (!document.hidden) await poll();
      if (cancelled) return;
      const delay = liveRunningRef.current ? POLL_ACTIVE_MS : POLL_IDLE_MS;
      timer = window.setTimeout(() => void tick(), delay);
    };

    void tick();

    // Coming back to the tab should feel current, not up to 20 s stale.
    const onVisible = () => {
      if (!document.hidden) void poll();
    };
    document.addEventListener("visibilitychange", onVisible);

    return () => {
      cancelled = true;
      if (timer != null) window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [loadDoneCells]);

  return { live, doneCells };
}
