/** Keep keyboard review, map focus and the current pending footprint in sync. */

function typingTarget(target: EventTarget | null) {
  return target instanceof HTMLElement && Boolean(target.closest(
    'input,textarea,select,button,table,[contenteditable="true"],[role="dialog"],[role="separator"]',
  ));
}
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Feature, FeatureCollection } from "geojson";
import { getApiArea } from "../lib/apiClient";
import {
  reviewReceipts,
  decideBatch,
  decideDetection,
  fetchDetectionSummaries,
  fetchDetections,
} from "../lib/detectionsApi";
import type { LayerPlan } from "../lib/layerScope";
import {
  historyEntryFor,
  lastHistoryEntry,
  nextUndecided,
  popHistory,
  popHistoryMatching,
  pushHistory,
  remainingUndecidedIds,
  retainDecisionsFor,
  rowFromFeature,
  sortQueueRows,
  withBatchDecision,
  withDecision,
  withoutDecisions,
} from "../lib/reviewQueue";
import type {
  Decision,
  DecisionMap,
  HistoryEntry,
  QueueRow,
  QueueSort,
  SelProps,
} from "../types";

/** Collaborators the review loop needs but does not own. */
export interface UseReviewQueueDeps {
  /**
   * Schedule a debounced confirmed-layer + stats refresh after a verdict.
   * Must not block the next keypress — local UI already reflects the decision.
   */
  scheduleDetectionRefresh: () => void;
  /** Write the sidebar status line (errors, progress). */
  setStatusMessage: (msg: string | null) => void;
  /** Force the unconfirmed/scan GeoJSON layer to repaint. */
  bumpScanVersion: () => void;
  /** Reveal the unconfirmed layer when new pending rows arrive. */
  showScanLayer: () => void;
  /** Clear a batch fly-to override so review focus wins the camera. */
  clearFlyOverride: () => void;
  /** True while a scan/paint/merge is rewriting the queue — suspends review keys. */
  busy: boolean;
  /**
   * Where pending polygons should come from. Omitted in tests, which load the
   * whole pending layer. `"wait"` means the city is large and the map has
   * not reported a viewport yet — update the list, leave the map alone.
   */
  getPendingLayerScope?: () => LayerPlan;
  /** Abort the previous pending-geometry request. Omitted in tests. */
  takePendingSignal?: () => AbortSignal;
}

export interface UseReviewQueueResult {
  // --- data ---
  scanFeatures: Feature[];
  /**
   * Unconfirmed layer for the MAP: every scanned feature, including ones this
   * session rejected. Rejected rows are hidden by styling rather than removed so
   * a verdict never changes the feature set — that is what keeps the map on the
   * cheap `setStyle` path instead of rebuilding every polygon.
   */
  scanResults: FeatureCollection | null;
  /** Same layer for EXPORT/counting: rejected rows removed, verdicts applied. */
  scanExportResults: FeatureCollection | null;
  queue: QueueRow[];
  qIndex: number;
  decisions: DecisionMap;
  history: HistoryEntry[];
  focused: QueueRow | undefined;
  reviewedCount: number;
  remainingIds: number[];
  /** True when at least one item still needs a decision. */
  reviewActive: boolean;
  /** Bumped whenever the map should re-run its fly-to. */
  flyVersion: number;

  // --- list controls ---
  queueSort: QueueSort;
  setQueueSort: (s: QueueSort) => void;
  queueUndecidedOnly: boolean;
  setQueueUndecidedOnly: (v: boolean) => void;
  /** Attach to the focused row so it scrolls into view. */
  focusedRowRef: React.MutableRefObject<HTMLDivElement | null>;

  // --- actions ---
  hydratePendingQueue: (
    resetFocus?: boolean,
    opts?: { preserveDecisions?: boolean },
  ) => Promise<boolean>;
  /** Seed the queue from an already-fetched pending collection (cold load). */
  applyPendingFeatures: (feats: Feature[]) => void;
  /** Seed the queue from geometry-free summary rows. Does not touch the map. */
  applyPendingSummaries: (rows: QueueRow[]) => void;
  /** Invalidate in-flight pending-polygon fetches and return the new generation. */
  beginMapLayer: () => number;
  /** Apply polygons only if no newer map fetch has started. */
  commitMapLayer: (gen: number, feats: Feature[]) => void;
  /** Add one scan square's features to the list and the map without a full reload. */
  appendScanFeatures: (feats: Feature[], opts?: { reveal?: boolean }) => void;
  focusRow: (i: number) => void;
  decideRow: (row: QueueRow, decision: Decision) => Promise<void>;
  decideFocused: (decision: Decision) => Promise<void>;
  skip: () => void;
  undo: () => Promise<void>;
  decideAllRemaining: (decision: Decision) => Promise<void>;
  /** Focus the queue row for a detection id, if present. Returns true when found. */
  focusDetectionId: (id: number, opts?: { fly?: boolean }) => boolean;

  // --- escape hatches for flows App still owns (erase, merge, batch poll) ---
  setDecisions: React.Dispatch<React.SetStateAction<DecisionMap>>;
  bumpFlyVersion: () => void;
}

export function useReviewQueue(deps: UseReviewQueueDeps): UseReviewQueueResult {
  const [scanFeatures, setScanFeatures] = useState<Feature[]>([]);
  const [queue, setQueue] = useState<QueueRow[]>([]);
  const [qIndex, setQIndex] = useState(0);
  const qIndexRef = useRef(0);
  qIndexRef.current = qIndex;
  const [decisions, setDecisions] = useState<DecisionMap>({});
  const [history, setHistory] = useState<HistoryEntry[]>([]);
  const [flyVersion, setFlyVersion] = useState(0);
  const [queueSort, setQueueSort] = useState<QueueSort>("confidence");
  const [queueUndecidedOnly, setQueueUndecidedOnly] = useState(false);

  const focusedRowRef = useRef<HTMLDivElement | null>(null);
  // Guards keyboard/button races: one in-flight decision at a time so a held Y
  // (or a re-registered handler) can't advance two detections at once.
  const decideBusyRef = useRef(false);
  // Ignore stale hydrate responses when several scans/erases overlap.
  const hydrateGenRef = useRef(0);
  // Separate from hydrate: a pan can replace polygons without discarding the queue.
  const mapGenRef = useRef(0);
  const queueRef = useRef(queue);
  queueRef.current = queue;
  const decisionsRef = useRef(decisions);
  decisionsRef.current = decisions;
  const historyRef = useRef(history);
  historyRef.current = history;
  const queueSortRef = useRef(queueSort);
  queueSortRef.current = queueSort;

  // Latest deps read from stable callbacks, so extracting this hook does not
  // re-create every action on each App render.
  const depsRef = useRef(deps);
  depsRef.current = deps;

  // Map layer: stable feature set. The map styles by `decisions`, so rejected
  // rows are drawn invisible instead of being filtered out here.
  const scanResults: FeatureCollection | null = useMemo(() => {
    if (scanFeatures.length === 0) return null;
    return { type: "FeatureCollection", features: scanFeatures };
  }, [scanFeatures]);

  // Export/count view: rejected removed, accepted recoloured to confirmed.
  const scanExportResults: FeatureCollection | null = useMemo(() => {
    if (scanFeatures.length === 0) return null;
    const features = scanFeatures
      .filter(
        (f) => decisions[Number((f.properties as SelProps)?.id)] !== "rejected",
      )
      .map((f) => {
        const id = Number((f.properties as SelProps)?.id);
        const status = decisions[id] ?? "pending";
        return { ...f, properties: { ...f.properties, status } };
      });
    return { type: "FeatureCollection", features };
  }, [scanFeatures, decisions]);

  const focused = queue[qIndex] as QueueRow | undefined;
  const reviewedCount = useMemo(
    () => Object.keys(decisions).length,
    [decisions],
  );
  const remainingIds = useMemo(
    () => remainingUndecidedIds(queue, decisions),
    [queue, decisions],
  );
  const reviewActive = queue.length > 0 && remainingIds.length > 0;

  /** Re-order the review queue when the sort mode changes (keeps focus on same id). */
  useEffect(() => {
    setQueue((prev) => {
      const focusId = prev[qIndex]?.id;
      const next = sortQueueRows(prev, queueSort);
      if (focusId != null) {
        const ni = next.findIndex((r) => r.id === focusId);
        if (ni >= 0) setQIndex(ni);
      }
      return next;
    });
    // Only react to sort changes — not every qIndex tick
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queueSort]);

  /** Keep the focused review row visible inside the scrollable list. */
  useEffect(() => {
    focusedRowRef.current?.scrollIntoView({ block: "nearest" });
  }, [qIndex]);

  /**
   * Ask the map to re-centre on the focused building.
   *
   * A counter rather than a position: re-flying to the *same* building needs to
   * be a change the map notices, and an unchanged pair of coordinates would not be.
   */
  const bumpFlyVersion = useCallback(() => setFlyVersion((v) => v + 1), []);

  /**
   * Move review focus to queue index `i` and refresh map fly-to + focus ring.
   *
   * Deliberately does NOT bump the scan layer's data version: the focus ring is
   * a style change, and the map now restyles in place. Bumping here used to
   * rebuild every pending polygon on each Y/N/Space press.
   */
  const focusRow = useCallback((i: number) => {
    depsRef.current.clearFlyOverride();
    setQIndex(i);
    setFlyVersion((v) => v + 1);
  }, []);

  /** Seed queue state from a pending FeatureCollection already in hand. */
  const applyPendingFeatures = useCallback((feats: Feature[]) => {
    setScanFeatures(feats);
    setQueue(sortQueueRows(feats.map(rowFromFeature), queueSortRef.current));
    setDecisions({});
    setHistory([]);
    setQIndex(0);
  }, []);

  /** Replace the review list from summary rows. Leaves map polygons as they are. */
  const applyPendingSummaries = useCallback((rows: QueueRow[]) => {
    setQueue(sortQueueRows(rows, queueSortRef.current));
    setDecisions({});
    setHistory([]);
    setQIndex(0);
  }, []);

  const beginMapLayer = useCallback(() => ++mapGenRef.current, []);

  const commitMapLayer = useCallback((gen: number, feats: Feature[]) => {
    if (gen !== mapGenRef.current) return;
    setScanFeatures(feats);
    depsRef.current.bumpScanVersion();
  }, []);

  /**
   * Fold one square's saved footprints into the list and the map.
   * Bumps the map generation so an in-flight viewport fetch cannot wipe them.
   */
  const appendScanFeatures = useCallback(
    (feats: Feature[], opts?: { reveal?: boolean }) => {
      if (feats.length === 0) return;
      mapGenRef.current += 1;
      setScanFeatures((prev) => {
        const seen = new Set(
          prev.map((f) => Number((f.properties as SelProps)?.id)),
        );
        const added = feats.filter((f) => {
          const id = Number((f.properties as SelProps)?.id);
          return id > 0 && !seen.has(id);
        });
        return added.length ? [...prev, ...added] : prev;
      });
      setQueue((prev) => {
        const seen = new Set(prev.map((r) => r.id));
        const rows = feats
          .map(rowFromFeature)
          .filter((r) => r.id > 0 && !seen.has(r.id));
        return rows.length
          ? sortQueueRows([...prev, ...rows], queueSortRef.current)
          : prev;
      });
      depsRef.current.bumpScanVersion();
      if (opts?.reveal !== false) depsRef.current.showScanLayer();
    },
    [],
  );

  /**
   * Rebuild the review queue from all `pending` rows in the database (source of truth).
   *
   * The list comes from the geometry-free summary. Polygons are loaded for the
   * map only: the whole table when the queue is small, the viewport when it is not.
   *
   * @param resetFocus - If true, jump to the first queue item and fly the map there.
   * @param opts.preserveDecisions - Keep in-memory decisions that still match pending
   *   ids (used after scans so prior accepts/rejects are not lost).
   *
   * Used on cold load, after scans, and after paint saves so a scan that finds 0
   * new buildings does not wipe existing undecided items from the UI.
   */
  const hydratePendingQueue = useCallback(
    async (resetFocus = true, opts?: { preserveDecisions?: boolean }) => {
      const gen = ++hydrateGenRef.current;
      const signal = depsRef.current.takePendingSignal?.();
      const summary = await fetchDetectionSummaries("pending", signal);
      if (gen !== hydrateGenRef.current) return false;
      // `null` means the request failed, not "the database has nothing pending".
      // Treating the two the same wiped the queue — and this session's verdicts —
      // whenever the API blipped mid-scan, so fail closed and keep what we have.
      if (!summary) return false;
      const ids = new Set(summary.map((r) => r.id));
      setQueue(sortQueueRows(summary, queueSortRef.current));
      if (opts?.preserveDecisions) {
        setDecisions((d) => retainDecisionsFor(d, ids));
      } else {
        setDecisions({});
        setHistory([]);
      }
      if (resetFocus) {
        setQIndex(0);
        setFlyVersion((v) => v + 1);
      }
      const scope = depsRef.current.getPendingLayerScope?.() ?? {
        mode: "all" as const,
      };
      if (scope.mode === "wait") {
        depsRef.current.showScanLayer();
        return true;
      }
      const mapGen = ++mapGenRef.current;
      const pending = await fetchDetections(
        "pending",
        scope.mode === "bbox" ? scope.bbox : undefined,
        signal,
      );
      if (mapGen !== mapGenRef.current) return false;
      // A failed polygon fetch must not blank the buildings already on screen.
      if (!pending) return false;
      setScanFeatures((pending.features ?? []) as Feature[]);
      depsRef.current.bumpScanVersion();
      depsRef.current.showScanLayer();
      return true;
    },
    [],
  );

  /**
   * Accept or reject one queue row: update UI immediately, persist in background.
   * `decideBusyRef` stays set until the POST settles so held keys cannot decide
   * two rows against one stale snapshot.
   */
  const decideRow = useCallback(
    async (row: QueueRow, decision: Decision) => {
      if (decideBusyRef.current || decisionsRef.current[row.id]) return;
      decideBusyRef.current = true;
      const q = queueRef.current;
      const nextDecisions = withDecision(
        decisionsRef.current,
        row.id,
        decision,
      );
      decisionsRef.current = nextDecisions;
      setDecisions(nextDecisions);
      setHistory((h) => pushHistory(h, historyEntryFor(q, row.id)));
      const i = q.findIndex((r) => r.id === row.id);
      focusRow(nextUndecided(q, i + 1, nextDecisions));
      depsRef.current.scheduleDetectionRefresh();

      try {
        const ok = await decideDetection(
          row.id,
          decision === "confirmed" ? "confirm" : "reject",
          row.revision,
        );
        if (!ok) {
          setDecisions((prev) => withoutDecisions(prev, [row.id]));
          setHistory((h) => popHistoryMatching(h, [row.id]));
          depsRef.current.setStatusMessage(
            "Decision not saved. Refresh and inspect the record before retrying.",
          );
          void hydratePendingQueue(false, { preserveDecisions: true });
          depsRef.current.scheduleDetectionRefresh();
        }
      } finally {
        decideBusyRef.current = false;
      }
    },
    [focusRow],
  );

  /** Accept or reject whichever row is currently focused in the review list. */
  const decideFocused = useCallback(
    async (decision: Decision) => {
      // Read qIndex through a ref: Space then Y in one frame used to decide the
      // pre-skip row because keyHandlersRef still held the previous closure.
      const row = queueRef.current[qIndexRef.current] ?? focused;
      if (row && !decisionsRef.current[row.id]) await decideRow(row, decision);
    },
    [focused, decideRow],
  );

  /** Move focus to the next undecided row without recording a decision (Space key). */
  const skip = useCallback(() => {
    if (queueRef.current.length === 0) return;
    focusRow(
      nextUndecided(
        queueRef.current,
        qIndexRef.current + 1,
        decisionsRef.current,
      ),
    );
  }, [focusRow]);

  /** Revert the most recent accept/reject (single or batch) and restore pending. */
  const undo = useCallback(async () => {
    const last = lastHistoryEntry(historyRef.current);
    if (!last || decideBusyRef.current) return;
    decideBusyRef.current = true;
    const restored: DecisionMap = {};
    for (const id of last.ids) {
      const d = decisionsRef.current[id];
      if (d) restored[id] = d;
    }
    setHistory((h) => popHistory(h));
    setDecisions((d) => withoutDecisions(d, last.ids));
    focusRow(last.index);
    depsRef.current.scheduleDetectionRefresh();

    try {
      const ok =
        last.ids.every((id) => reviewReceipts.has(`${getApiArea()}:${id}`))
          ? await decideBatch(
              last.ids,
              "pending",
              Object.fromEntries(
                last.ids.map((id) => [
                  String(id),
                  reviewReceipts.get(`${getApiArea()}:${id}`) || "missing",
                ]),
              ),
            )
          : await decideBatch(last.ids, "pending");
      if (!ok) {
        setDecisions((d) => ({ ...d, ...restored }));
        setHistory((h) => pushHistory(h, last));
        depsRef.current.setStatusMessage("undo failed — is the API up?");
        depsRef.current.scheduleDetectionRefresh();
      }
    } finally {
      decideBusyRef.current = false;
    }
  }, [focusRow]);

  /** Accept or reject every remaining undecided detection in one API batch. */
  const decideAllRemaining = useCallback(async (decision: Decision) => {
    const ids = remainingUndecidedIds(queueRef.current, decisionsRef.current);
    if (ids.length === 0 || decideBusyRef.current) return;
    const startIndex = qIndexRef.current;
    decideBusyRef.current = true;
    setDecisions((d) => withBatchDecision(d, ids, decision));
    setHistory((h) => pushHistory(h, { ids, index: startIndex }));
    depsRef.current.scheduleDetectionRefresh();

    try {
      const ok =
        queueRef.current
          .filter((row) => ids.includes(row.id))
          .every((row) => row.revision)
          ? await decideBatch(
              ids,
              decision,
              Object.fromEntries(
                queueRef.current
                  .filter((r) => ids.includes(r.id))
                  .map((r) => [String(r.id), r.revision || "missing"]),
              ),
            )
          : await decideBatch(ids, decision);
      if (!ok) {
        setDecisions((d) => withoutDecisions(d, ids));
        setHistory((h) => popHistoryMatching(h, ids));
        depsRef.current.setStatusMessage(
          "batch decision failed — is the API up?",
        );
        depsRef.current.scheduleDetectionRefresh();
      }
    } finally {
      decideBusyRef.current = false;
    }
  }, []);

  /** Map selections update review focus without navigating; explicit jumps still fly. */
  const focusDetectionId = useCallback(
    (id: number, opts?: { fly?: boolean }) => {
      const i = queue.findIndex((r) => r.id === id);
      if (i < 0) return false;
      if (opts?.fly === false) {
        setQIndex(i);
      } else {
        focusRow(i);
      }
      return true;
    },
    [queue, focusRow],
  );

  // Keyboard review mode. Handlers live in a ref so we register the listener once
  // per queue presence (avoids duplicate handlers after leave/re-enter) while
  // always reading the latest decide/skip/undo closures.
  const keyHandlersRef = useRef({
    decideFocused,
    skip,
    undo,
    decideAllRemaining,
    // While a scan/paint/merge is rewriting the queue, review keys must not fire:
    // a decide against a mid-replacement queue can act on a row that is about to
    // disappear and desync the sidebar from the database.
    busy: false,
  });
  keyHandlersRef.current = {
    decideFocused,
    skip,
    undo,
    decideAllRemaining,
    busy: deps.busy,
  };

  /**
   * Global keyboard shortcuts while the review queue is non-empty.
   * Y/→ confirm, N/← reject, Space skip, U undo, A accept all remaining.
   * Ignored when focus is in form fields (input, textarea, select).
   */
  useEffect(() => {
    if (queue.length === 0) return;
    const handler = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      // Do not steal keys while the user is typing in sidebar controls.
      if (
        typingTarget(t) ||
        e.repeat ||
        e.ctrlKey ||
        e.metaKey ||
        e.altKey ||
        document.querySelector('[aria-modal="true"]')
      )
        return;
      const h = keyHandlersRef.current;
      if (h.busy) return; // queue is being rewritten by a scan/paint/merge
      const k = e.key;
      if (k === "y" || k === "Y" || k === "ArrowRight") {
        e.preventDefault();
        void h.decideFocused("confirmed");
      } else if (k === "n" || k === "N" || k === "ArrowLeft") {
        e.preventDefault();
        void h.decideFocused("rejected");
      } else if (k === " ") {
        e.preventDefault();
        h.skip();
      } else if (k === "u" || k === "U") {
        e.preventDefault();
        void h.undo();
      } else if ((k === "a" || k === "A")) {
        e.preventDefault();
        void h.decideAllRemaining("confirmed");
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [queue.length]);

  return {
    scanFeatures,
    scanResults,
    scanExportResults,
    queue,
    qIndex,
    decisions,
    history,
    focused,
    reviewedCount,
    remainingIds,
    reviewActive,
    flyVersion,
    queueSort,
    setQueueSort,
    queueUndecidedOnly,
    setQueueUndecidedOnly,
    focusedRowRef,
    hydratePendingQueue,
    applyPendingFeatures,
    applyPendingSummaries,
    beginMapLayer,
    commitMapLayer,
    appendScanFeatures,
    focusRow,
    decideRow,
    decideFocused,
    skip,
    undo,
    decideAllRemaining,
    focusDetectionId,
    setDecisions,
    bumpFlyVersion,
  };
}
