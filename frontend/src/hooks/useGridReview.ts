/** Load grid progress and update the selected cell after a reviewer changes its status. */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FeatureCollection } from "geojson";
import { getReviewerId } from "../lib/reviewerId";
import { getApiArea } from "../lib/apiClient";
import {
  applyGridStatuses,
  gridReviewState,
  type GridReviewState,
  bboxToLeafletBounds,
  cellSortKey,
  communityStatusOf,
  completeGridSection,
  fetchGridSections,
  fetchGridStatuses,
  fetchGridSummary,
  fetchNextGridSection,
  reopenGridSection,
  setCommunityReview,
  type CommunityStatus,
  type GridReviewSummary,
} from "../lib/gridReviewApi";

/** Bounding box as the grid API returns it. */
interface GridBBox {
  west: number;
  south: number;
  east: number;
  north: number;
}

function resumeKeys() {
  const area = getApiArea();
  return {
    enabled: `cv-grid-review-enabled:${area}`,
    active: `cv-grid-review-active:${area}`,
  };
}

function readResumeActive(): string | null {
  try {
    return localStorage.getItem(resumeKeys().active);
  } catch {
    return null;
  }
}

function writeResumeActive(cellId: string | null) {
  try {
    const { active } = resumeKeys();
    if (cellId) localStorage.setItem(active, cellId);
    else localStorage.removeItem(active);
  } catch {
    /* private mode */
  }
}

function writeResumeEnabled(enabled: boolean) {
  try {
    const { enabled: key } = resumeKeys();
    if (enabled) localStorage.setItem(key, "1");
    else localStorage.removeItem(key);
  } catch {
    /* private mode */
  }
}

function bboxFromFeatureProps(props: Record<string, unknown>): GridBBox | null {
  const west = Number(props.west);
  const south = Number(props.south);
  const east = Number(props.east);
  const north = Number(props.north);
  if (![west, south, east, north].every(Number.isFinite)) return null;
  return { west, south, east, north };
}

export interface UseGridReviewResult {
  gridReviewEnabled: boolean;
  gridReviewLoading: boolean;
  gridSections: FeatureCollection | null;
  gridActiveId: string | null;
  gridSummary: GridReviewSummary | null;
  /** Leaflet bounds of the active cell — also drives the highlight rectangle. */
  gridFitBounds: [[number, number], [number, number]] | null;
  /** Bumped when the map should fly to the active cell. */
  gridFitVersion: number;
  /** True during a complete/reopen/next API call (disables the buttons). */
  gridBusy: boolean;
  gridLoadError: string | null;
  /** Why the last Mark complete / Remove mark failed, if it did. */
  gridActionError: string | null;
  /** Bumped whenever another reviewer's statuses were patched in (map restyle key). */
  gridStatusVersion: number;

  setGridReviewMode: (enabled: boolean, opts?: { keepView?: boolean }) => Promise<void>;
  /**
   * Pull everyone's cell statuses and patch the loaded grid. Resolves false when
   * the result was dropped (own mark in flight) so the caller retries next poll.
   */
  syncGridStatuses: () => Promise<boolean>;
  onSelectGridSection: (props: Record<string, unknown>) => void;
  onFocusGridSection: (cellId: string) => boolean;
  onMarkGridSectionComplete: () => Promise<void>;
  onMarkGridSectionAiReviewed: () => Promise<void>;
  onUndoGridSectionComplete: () => Promise<void>;
  onNextUnreviewedGridSection: () => Promise<void>;
  onFlagCommunity: () => Promise<void>;
  onMarkCommunityReviewed: () => Promise<void>;
  onClearCommunity: () => Promise<void>;
  onNextFlaggedGridSection: () => void;
  gridSectionStatus: (cellId: string | null) => GridReviewState | null;
  gridCommunityStatus: (cellId: string | null) => CommunityStatus | null;
}

export function useGridReview(): UseGridReviewResult {
  const [gridReviewEnabled, setGridReviewEnabled] = useState(false);
  const [gridReviewLoading, setGridReviewLoading] = useState(false);
  const [gridSections, setGridSections] = useState<FeatureCollection | null>(null);
  const [gridActiveId, setGridActiveId] = useState<string | null>(null);
  const [gridSummary, setGridSummary] = useState<GridReviewSummary | null>(null);
  const [gridFitBounds, setGridFitBounds] = useState<
    [[number, number], [number, number]] | null
  >(null);
  const [gridFitVersion, setGridFitVersion] = useState(0);
  const [gridBusy, setGridBusy] = useState(false);
  const [gridLoadError, setGridLoadError] = useState<string | null>(null);
  const [gridActionError, setGridActionError] = useState<string | null>(null);
  const [gridStatusVersion, setGridStatusVersion] = useState(0);
  /** Ignore stale Grid Review fetches if the user toggles off mid-request. */
  const gridLoadGenRef = useRef(0);
  /** Bumped around this reviewer's own complete/reopen so a concurrent sync is dropped. */
  const gridMutationGenRef = useRef(0);
  const actionBusyRef = useRef(false);
  const gridSectionsRef = useRef<FeatureCollection | null>(null);
  gridSectionsRef.current = gridSections;
  const cellsById = useMemo(() => new Map(
    gridSections?.features.map((feature) => [String(feature.properties?.id ?? ""), feature]),
  ), [gridSections]);

  const flaggedCells = useMemo(() => Array.from(cellsById.values())
    .map((feature) => feature.properties ?? {})
    .filter((props) => props.community_status === "flagged")
    .sort((a, b) => {
      const ka = cellSortKey(String(a.id));
      const kb = cellSortKey(String(b.id));
      return ka[0] - kb[0] || ka[1] - kb[1];
    }), [cellsById]);

  /**
   * Move the "you are here" square.
   *
   * Everything that changes which square the reviewer is working on goes through
   * this one function — clicking a square, marking one done, pressing Next. It
   * sets which square is highlighted and, unless told otherwise, asks the map to
   * fly there. Passing nulls means "no square is active", which clears the
   * highlight rather than leaving a stale box drawn on the map.
   */
  const applyGridFocus = useCallback(
    (nextId: string | null, nextBbox: GridBBox | null, opts?: { fly?: boolean }) => {
      setGridActiveId(nextId);
      writeResumeActive(nextId);
      if (nextBbox) {
        setGridFitBounds(bboxToLeafletBounds(nextBbox));
        if (opts?.fly !== false) {
          setGridFitVersion((v) => v + 1);
        }
      } else {
        // No target: clear the highlight too, or the map keeps drawing the
        // previous active square after the queue is done.
        setGridFitBounds(null);
      }
    },
    []
  );

  /** Patch one cell in the in-memory FeatureCollection (no ~2 MB refetch). */
  const patchGridFeature = useCallback(
    (cellId: string, status: "pending" | "complete", completedAt: string | null, reviewer: string | null) => {
      setGridSections((prev) => {
        if (!prev) return prev;
        return {
          ...prev,
          features: prev.features.map((f) => {
            const props = (f.properties ?? {}) as Record<string, unknown>;
            if (String(props.id ?? "") !== cellId) return f;
            return { ...f, properties: { ...props, status, completed_at: completedAt, reviewer } };
          }),
        };
      });
    },
    []
  );

  /**
   * Look up whether one square is still pending or already finished.
   *
   * Used to grey out the wrong button: there is no point offering "Mark
   * complete" on a square that is already complete, or "Remove mark" on one that
   * was never finished. Returns null when the square is unknown.
   */
  const gridSectionStatus = useCallback(
    (cellId: string | null): GridReviewState | null => {
      if (!cellId) return null;
      const feat = cellsById.get(cellId);
      if (!feat) return null;
      const status = String(
        ((feat.properties ?? {}) as Record<string, unknown>).status ?? "pending"
      );
      return gridReviewState({ ...feat.properties, status });
    },
    [cellsById]
  );

  const gridCommunityStatus = useCallback(
    (cellId: string | null): CommunityStatus | null => {
      if (!cellId) return null;
      const feat = cellsById.get(cellId);
      if (!feat) return null;
      return communityStatusOf((feat.properties ?? {}) as Record<string, unknown>);
    },
    [cellsById]
  );

  /** Click a land section on the map to make it the active review square. */
  const onSelectGridSection = useCallback(
    (props: Record<string, unknown>) => {
      if (!gridReviewEnabled || gridBusy) return;
      const id = String(props.id ?? "");
      if (!id) return;
      const west = Number(props.west);
      const south = Number(props.south);
      const east = Number(props.east);
      const north = Number(props.north);
      if (![west, south, east, north].every(Number.isFinite)) return;
      // Keep current zoom/pan — only move the active highlight.
      applyGridFocus(id, { west, south, east, north }, { fly: false });
    },
    [gridReviewEnabled, gridBusy, applyGridFocus]
  );

  const onFocusGridSection = useCallback((cellId: string) => {
    if (!gridReviewEnabled || gridBusy) return false;
    const feature = cellsById.get(cellId);
    const bbox = feature ? bboxFromFeatureProps(feature.properties ?? {}) : null;
    if (!bbox) return false;
    applyGridFocus(cellId, bbox);
    return true;
  }, [gridReviewEnabled, gridBusy, cellsById, applyGridFocus]);

  /**
   * Enable Grid Review: load sections, resume last cell or first pending. Disable: hide UI only.
   *
   * `keepView` loads the grid without choosing a square or moving the map: the
   * reviewer picks a square where they already are.
   */
  const setGridReviewMode = useCallback(
    async (enabled: boolean, opts?: { keepView?: boolean }) => {
      if (!enabled) {
        gridLoadGenRef.current += 1;
        writeResumeEnabled(false);
        setGridReviewEnabled(false);
        setGridSections(null);
        setGridActiveId(null);
        setGridSummary(null);
        setGridFitBounds(null);
        setGridReviewLoading(false);
        setGridBusy(false);
        setGridLoadError(null);
        setGridActionError(null);
        return;
      }
      const loadGen = ++gridLoadGenRef.current;
      writeResumeEnabled(true);
      setGridReviewEnabled(true);
      setGridReviewLoading(true);
      setGridLoadError(null);
      setGridActionError(null);
      try {
        const [sections, summary, nxt] = await Promise.all([
          fetchGridSections(),
          fetchGridSummary(),
          fetchNextGridSection(),
        ]);
        if (loadGen !== gridLoadGenRef.current) return;
        if (!sections || !summary) {
          setGridLoadError(
            "Could not load the scanned-cell grid (API busy or unreachable). Toggle off, wait a moment, and try again."
          );
          setGridSections(null);
          setGridSummary(null);
          return;
        }
        if (!sections.features.length) {
          setGridLoadError(
            "No batch-scanned cells found. Turn on “Scanned cells (batch)” to confirm the overlay loaded, then retry."
          );
        }
        setGridSections(sections);
        setGridSummary(summary);
        if (opts?.keepView) return;
        const storedId = readResumeActive();
        const storedFeat = storedId
          ? sections.features.find(
              (f) => String(((f.properties ?? {}) as Record<string, unknown>).id ?? "") === storedId
            )
          : undefined;
        const storedProps = (storedFeat?.properties ?? {}) as Record<string, unknown>;
        const storedBbox = storedFeat ? bboxFromFeatureProps(storedProps) : null;
        const storedPending =
          storedFeat && String(storedProps.status ?? "pending") !== "complete" && storedBbox;
        if (storedPending && storedId && storedBbox) {
          applyGridFocus(storedId, storedBbox);
        } else if (nxt && !nxt.done && nxt.next_id && nxt.next_bbox) {
          applyGridFocus(nxt.next_id, nxt.next_bbox);
        } else {
          applyGridFocus(null, null);
        }
      } finally {
        if (loadGen === gridLoadGenRef.current) {
          setGridReviewLoading(false);
        }
      }
    },
    [applyGridFocus]
  );

  const restoredRef = useRef(false);
  useEffect(() => {
    if (restoredRef.current) return;
    restoredRef.current = true;
    try {
      if (localStorage.getItem(resumeKeys().enabled) === "1") {
        void setGridReviewMode(true);
      }
    } catch {
      /* private mode */
    }
  }, [setGridReviewMode]);

  /**
   * "Mark section complete" — record that this square has been fully reviewed.
   *
   * The map and the selection stay put: reviewers keep scanning around the
   * square they just finished, and "Remove mark" stays one click away if the
   * mark was a mistake. Jumping to the next square is Next Unreviewed's job.
   *
   * If the save fails the square is deliberately left pending and an error is
   * shown. Showing it as complete when the database disagrees is how a square
   * silently goes unreviewed, which is worse than an error message: the whole
   * point of Grid Review is being able to trust that the city was swept.
   */
  const markGridSection = useCallback(async (aiReviewed = false) => {
    if (!gridActiveId || gridBusy || actionBusyRef.current) return;
    const before = gridSectionStatus(gridActiveId);
    if (!before || before === (aiReviewed ? "ai_reviewed" : "complete")) return;
    const completedId = gridActiveId;
    actionBusyRef.current = true;
    const loadGen = gridLoadGenRef.current;
    setGridBusy(true);
    setGridActionError(null);
    gridMutationGenRef.current += 1;
    try {
      const outcome = await completeGridSection(completedId, aiReviewed);
      if (loadGen !== gridLoadGenRef.current) return;
      if (!outcome.ok) {
        // Leave the cell pending: pretending it saved is how sections go missing.
        setGridActionError(`Could not mark ${completedId} complete — ${outcome.error}`);
        return;
      }
      const result = outcome.result;
      patchGridFeature(completedId, "complete", result.completed_at, result.reviewer ?? (aiReviewed ? "codex" : getReviewerId()));
      setGridStatusVersion((v) => v + 1);
      setGridSummary((s) => {
        if (!s) return s;
        const complete = Math.min(s.total, s.complete + (before === "pending" ? 1 : 0));
        return {
          ...s,
          complete,
          ai_reviewed: Math.max(0, (s.ai_reviewed ?? 0) + (aiReviewed ? 1 : 0) - (before === "ai_reviewed" ? 1 : 0)),
          pending: Math.max(0, s.total - complete),
          active_id: result.next_id,
          done: result.done,
        };
      });
    } finally {
      gridMutationGenRef.current += 1;
      actionBusyRef.current = false;
      if (loadGen === gridLoadGenRef.current) setGridBusy(false);
    }
  }, [gridActiveId, gridBusy, gridSectionStatus, patchGridFeature]);

  const onMarkGridSectionComplete = useCallback(() => markGridSection(false), [markGridSection]);
  const onMarkGridSectionAiReviewed = useCallback(() => markGridSection(true), [markGridSection]);

  /**
   * "Remove mark" — reopen a square that was marked complete by mistake.
   *
   * Focus deliberately stays on the reopened square rather than jumping away, so
   * the reviewer can immediately carry on working in the place they just fixed.
   */
  const onUndoGridSectionComplete = useCallback(async () => {
    if (!gridActiveId || gridBusy || actionBusyRef.current) return;
    const before = gridSectionStatus(gridActiveId);
    if (!before || before === "pending") return;
    const cellId = gridActiveId;
    actionBusyRef.current = true;
    const loadGen = gridLoadGenRef.current;
    setGridBusy(true);
    setGridActionError(null);
    gridMutationGenRef.current += 1;
    try {
      const outcome = await reopenGridSection(cellId);
      if (loadGen !== gridLoadGenRef.current) return;
      if (!outcome.ok) {
        setGridActionError(`Could not reopen ${cellId} — ${outcome.error}`);
        return;
      }
      const result = outcome.result;
      patchGridFeature(cellId, "pending", null, null);
      setGridStatusVersion((v) => v + 1);
      setGridSummary((s) => {
        if (!s) return s;
        const complete = Math.max(0, s.complete - 1);
        return {
          ...s,
          complete,
          ai_reviewed: Math.max(0, (s.ai_reviewed ?? 0) - (before === "ai_reviewed" ? 1 : 0)),
          pending: Math.max(0, s.total - complete),
          active_id: result.next_id,
          done: false,
        };
      });
      // Stay on the reopened square so the reviewer can continue there.
    } finally {
      gridMutationGenRef.current += 1;
      actionBusyRef.current = false;
      if (loadGen === gridLoadGenRef.current) setGridBusy(false);
    }
  }, [gridActiveId, gridBusy, gridSectionStatus, patchGridFeature]);

  const syncGridStatuses = useCallback(async (): Promise<boolean> => {
    if (!gridSectionsRef.current) return true;
    const loadGen = gridLoadGenRef.current;
    const mutationGen = gridMutationGenRef.current;
    const statuses = await fetchGridStatuses();
    if (!statuses) return false;
    if (loadGen !== gridLoadGenRef.current) return true;
    // Odd = own complete/reopen in flight; changed = one ran during the fetch.
    if (mutationGen % 2 === 1 || mutationGen !== gridMutationGenRef.current) return false;
    const current = gridSectionsRef.current;
    if (!current) return true;
    const { sections, changed, complete, aiReviewed, communityFlagged, communityReviewed } = applyGridStatuses(current, statuses);
    if (!changed) return true;
    setGridSections(sections);
    setGridStatusVersion((v) => v + 1);
    setGridSummary((s) =>
      s
        ? {
            ...s,
            complete,
            ai_reviewed: aiReviewed,
            pending: Math.max(0, s.total - complete),
            done: complete >= s.total,
            community_flagged: communityFlagged,
            community_reviewed: communityReviewed,
          }
        : s
    );
    return true;
  }, []);

  /**
   * "Next unreviewed" — skip ahead to the next square nobody has finished yet.
   *
   * The server decides which one that is, so two reviewers working at the same
   * time are not handed the same square. When nothing is left, the active
   * highlight is cleared — that empty state is what "the city is done" looks
   * like.
   */
  const patchCommunityStatus = useCallback((cellId: string, community: CommunityStatus | null) => {
    const current = gridSectionsRef.current;
    if (!current) return;
    let flagged = 0;
    let reviewed = 0;
    const features = current.features.map((f) => {
      const props = (f.properties ?? {}) as Record<string, unknown>;
      const nextProps = String(props.id ?? "") === cellId
        ? { ...props, community_status: community }
        : props;
      const mark = communityStatusOf(nextProps);
      if (mark === "flagged") flagged += 1;
      if (mark === "reviewed") reviewed += 1;
      if (nextProps === props) return f;
      return { ...f, properties: nextProps };
    });
    setGridSections({ ...current, features });
    setGridStatusVersion((v) => v + 1);
    setGridSummary((s) =>
      s ? { ...s, community_flagged: flagged, community_reviewed: reviewed } : s
    );
  }, []);

  const setCommunityMark = useCallback(async (action: "flag" | "reviewed" | "clear") => {
    if (!gridActiveId || gridBusy || actionBusyRef.current) return;
    const before = gridCommunityStatus(gridActiveId);
    if (action === "flag" && before === "flagged") return;
    if (action === "reviewed" && before === "reviewed") return;
    if (action === "clear" && !before) return;
    const cellId = gridActiveId;
    actionBusyRef.current = true;
    const loadGen = gridLoadGenRef.current;
    const failure =
      action === "flag"
        ? `Could not flag ${cellId} for community review`
        : action === "reviewed"
          ? `Could not mark ${cellId} community reviewed`
          : `Could not clear the community mark on ${cellId}`;
    setGridBusy(true);
    setGridActionError(null);
    gridMutationGenRef.current += 1;
    try {
      const outcome = await setCommunityReview(cellId, action);
      if (loadGen !== gridLoadGenRef.current) return;
      if (!outcome.ok) {
        setGridActionError(`${failure} — ${outcome.error}`);
        return;
      }
      patchCommunityStatus(cellId, outcome.result.community_status);
    } finally {
      gridMutationGenRef.current += 1;
      actionBusyRef.current = false;
      if (loadGen === gridLoadGenRef.current) setGridBusy(false);
    }
  }, [gridActiveId, gridBusy, gridCommunityStatus, patchCommunityStatus]);

  const onFlagCommunity = useCallback(() => setCommunityMark("flag"), [setCommunityMark]);
  const onMarkCommunityReviewed = useCallback(() => setCommunityMark("reviewed"), [setCommunityMark]);
  const onClearCommunity = useCallback(() => setCommunityMark("clear"), [setCommunityMark]);

  /**
   * Jump to the next cell already flagged for community review, in row/column order.
   * Wraps after the last one. Does nothing when the only flagged cell is already selected.
   */
  const onNextFlaggedGridSection = useCallback(() => {
    if (!gridReviewEnabled || gridBusy || !gridSections) return;
    const flagged = flaggedCells;
    if (!flagged.length) return;
    const current = flagged.findIndex((props) => String(props.id) === gridActiveId);
    const next = flagged[(current + 1) % flagged.length];
    if (String(next.id) === gridActiveId) return;
    const bbox = bboxFromFeatureProps(next);
    if (!bbox) return;
    applyGridFocus(String(next.id), bbox);
  }, [gridReviewEnabled, gridBusy, gridSections, flaggedCells, gridActiveId, applyGridFocus]);

  const onNextUnreviewedGridSection = useCallback(async () => {
    if (gridBusy || actionBusyRef.current) return;
    actionBusyRef.current = true;
    const loadGen = gridLoadGenRef.current;
    setGridBusy(true);
    try {
      const nxt = await fetchNextGridSection();
      if (loadGen !== gridLoadGenRef.current) return;
      if (!nxt || nxt.done || !nxt.next_id || !nxt.next_bbox) {
        applyGridFocus(null, null);
        return;
      }
      applyGridFocus(nxt.next_id, nxt.next_bbox);
    } finally {
      actionBusyRef.current = false;
      if (loadGen === gridLoadGenRef.current) setGridBusy(false);
    }
  }, [gridBusy, applyGridFocus]);

  return {
    gridReviewEnabled,
    gridReviewLoading,
    gridSections,
    gridActiveId,
    gridSummary,
    gridFitBounds,
    gridFitVersion,
    gridBusy,
    gridLoadError,
    gridActionError,
    gridStatusVersion,
    setGridReviewMode,
    syncGridStatuses,
    onSelectGridSection,
    onFocusGridSection,
    onMarkGridSectionComplete,
    onMarkGridSectionAiReviewed,
    onUndoGridSectionComplete,
    onNextUnreviewedGridSection,
    onFlagCommunity,
    onMarkCommunityReviewed,
    onClearCommunity,
    onNextFlaggedGridSection,
    gridSectionStatus,
    gridCommunityStatus,
  };
}
