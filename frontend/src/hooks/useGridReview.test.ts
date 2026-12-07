/** useGridReview — marking a cell or picking the Select tool must not move the map. */
import { act, renderHook, waitFor } from "@testing-library/react";
import type { FeatureCollection } from "geojson";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/gridReviewApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/gridReviewApi")>();
  return {
    ...actual,
    fetchGridSections: vi.fn(),
    fetchGridSummary: vi.fn(),
    fetchNextGridSection: vi.fn(),
    completeGridSection: vi.fn(),
    setCommunityReview: vi.fn(),
  };

});

import {
  completeGridSection,
  fetchGridSections,
  fetchGridSummary,
  fetchNextGridSection,
  setCommunityReview,
} from "../lib/gridReviewApi";
import { useGridReview } from "./useGridReview";

const bbox = (west: number) => ({ west, south: 42.15, east: west + 0.004, north: 42.154 });

function cell(id: string, west: number) {
  return {
    type: "Feature" as const,
    geometry: { type: "Point" as const, coordinates: [west, 42.152] },
    properties: { id, status: "pending", completed_at: null, ...bbox(west) },
  };
}

const sections: FeatureCollection = {
  type: "FeatureCollection",
  features: [cell("r1c1", -83.8), cell("r1c2", -83.7)],
};

describe("useGridReview", () => {
  beforeEach(() => {
    vi.mocked(fetchGridSections).mockResolvedValue(sections);
    vi.mocked(fetchGridSummary).mockResolvedValue({
      total: 2, complete: 0, pending: 2, active_id: "r1c1", done: false,
    });
    vi.mocked(fetchNextGridSection).mockResolvedValue({
      done: false, next_id: "r1c1", next_center: null, next_bbox: bbox(-83.8),
    });
    vi.mocked(completeGridSection).mockResolvedValue({
      ok: true,
      result: {
        cell_id: "r1c2", status: "complete", completed_at: "2026-10-02T16:40:00Z",
        done: false, next_id: "r1c1", next_center: null, next_bbox: bbox(-83.8),
      },
    });
  });

  it("keeps the map and the selection on the cell just marked complete", async () => {
    const { result } = renderHook(() => useGridReview());
    await act(async () => {
      await result.current.setGridReviewMode(true);
    });
    act(() => result.current.onSelectGridSection(sections.features[1].properties!));
    await waitFor(() => expect(result.current.gridActiveId).toBe("r1c2"));
    const versionBefore = result.current.gridFitVersion;
    const boundsBefore = result.current.gridFitBounds;

    await act(async () => {
      await result.current.onMarkGridSectionComplete();
    });

    expect(result.current.gridFitVersion).toBe(versionBefore);
    expect(result.current.gridFitBounds).toEqual(boundsBefore);
    expect(result.current.gridActiveId).toBe("r1c2");
    expect(result.current.gridSectionStatus("r1c2")).toBe("complete");
    expect(result.current.gridSummary?.complete).toBe(1);
  });

  it("loads the grid for the Select tool without moving the map or picking a cell", async () => {
    const { result } = renderHook(() => useGridReview());
    await act(async () => {
      await result.current.setGridReviewMode(true, { keepView: true });
    });

    expect(result.current.gridSections).toBe(sections);
    expect(result.current.gridFitVersion).toBe(0);
    expect(result.current.gridFitBounds).toBeNull();
    expect(result.current.gridActiveId).toBeNull();
  });

  it("still resumes at a cell when Grid Review is switched on normally", async () => {
    const { result } = renderHook(() => useGridReview());
    await act(async () => {
      await result.current.setGridReviewMode(true);
    });

    expect(result.current.gridActiveId).not.toBeNull();
    expect(result.current.gridFitVersion).toBe(1);
  });
  it("keeps automatically reviewed cells purple until approval without double-counting progress", async () => {
    const { result } = renderHook(() => useGridReview());
    await act(async () => { await result.current.setGridReviewMode(true); });
    act(() => result.current.onSelectGridSection(sections.features[1].properties!));
    const version = result.current.gridFitVersion;
    await act(async () => { await result.current.onMarkGridSectionAiReviewed(); });
    expect(completeGridSection).toHaveBeenLastCalledWith("r1c2", true);
    expect(result.current.gridSectionStatus("r1c2")).toBe("ai_reviewed");
    expect(result.current.gridSummary).toMatchObject({ complete: 1, ai_reviewed: 1, pending: 1 });
    await act(async () => { await result.current.onMarkGridSectionComplete(); });
    expect(completeGridSection).toHaveBeenLastCalledWith("r1c2", false);
    expect(result.current.gridSectionStatus("r1c2")).toBe("complete");
    expect(result.current.gridSummary).toMatchObject({ complete: 1, ai_reviewed: 0, pending: 1 });
    expect(result.current.gridFitVersion).toBe(version);
    // Existing green cells can be re-tagged when earlier automated checks is identified.
    await act(async () => { await result.current.onMarkGridSectionAiReviewed(); });
    expect(result.current.gridSummary).toMatchObject({ complete: 1, ai_reviewed: 1, pending: 1 });
  });

  it("jumps to a named scanned cell and refuses an unknown one", async () => {
    const { result } = renderHook(() => useGridReview());
    await act(async () => { await result.current.setGridReviewMode(true); });
    const version = result.current.gridFitVersion;
    act(() => { expect(result.current.onFocusGridSection("r1c2")).toBe(true); });
    expect(result.current.gridActiveId).toBe("r1c2");
    expect(result.current.gridFitVersion).toBe(version + 1);
    act(() => { expect(result.current.onFocusGridSection("r99c99")).toBe(false); });
    expect(result.current.gridActiveId).toBe("r1c2");
  });

  it("jumps to the next flagged cell in row-column order and wraps", async () => {
    const plain = cell("r2c0", -83.9);
    const later = cell("r10c1", -83.6);
    const earlier = cell("r2c1", -83.8);
    const flagged: FeatureCollection = {
      type: "FeatureCollection",
      features: [
        plain,
        { ...later, properties: { ...later.properties, community_status: "flagged" } },
        { ...earlier, properties: { ...earlier.properties, community_status: "flagged" } },
      ],
    };
    vi.mocked(fetchGridSections).mockResolvedValue(flagged);
    const { result } = renderHook(() => useGridReview());
    await act(async () => { await result.current.setGridReviewMode(true, { keepView: true }); });
    const version = result.current.gridFitVersion;
    act(() => result.current.onNextFlaggedGridSection());
    expect(result.current.gridActiveId).toBe("r2c1");
    expect(result.current.gridFitVersion).toBe(version + 1);
    act(() => result.current.onNextFlaggedGridSection());
    expect(result.current.gridActiveId).toBe("r10c1");
    act(() => result.current.onNextFlaggedGridSection());
    expect(result.current.gridActiveId).toBe("r2c1");
  });

  it("records a community review on the selected cell without changing completion", async () => {
    vi.mocked(setCommunityReview).mockResolvedValue({
      ok: true,
      result: { cell_id: "r1c2", community_status: "reviewed" },
    });
    const { result } = renderHook(() => useGridReview());
    await act(async () => { await result.current.setGridReviewMode(true, { keepView: true }); });
    act(() => result.current.onSelectGridSection(sections.features[1].properties!));
    await act(async () => { await result.current.onMarkCommunityReviewed(); });
    expect(setCommunityReview).toHaveBeenCalledWith("r1c2", "reviewed");
    expect(result.current.gridCommunityStatus("r1c2")).toBe("reviewed");
    expect(result.current.gridSectionStatus("r1c2")).toBe("pending");
    expect(result.current.gridSummary).toMatchObject({ community_reviewed: 1, community_flagged: 0, complete: 0 });
  });

  it("serializes a community mark and approval fired before React rerenders", async () => {
    let finish: ((value: Awaited<ReturnType<typeof setCommunityReview>>) => void) | undefined;
    vi.mocked(setCommunityReview).mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    vi.mocked(completeGridSection).mockClear();
    const { result } = renderHook(() => useGridReview());
    await act(async () => { await result.current.setGridReviewMode(true, { keepView: true }); });
    act(() => result.current.onSelectGridSection(sections.features[1].properties!));
    await act(async () => {
      void result.current.onFlagCommunity();
      void result.current.onMarkGridSectionComplete();
    });
    expect(completeGridSection).not.toHaveBeenCalled();
    await act(async () => { finish?.({ ok: true, result: { cell_id: "r1c2", community_status: "flagged" } }); });
    expect(result.current.gridSummary?.community_flagged).toBe(1);
    expect(result.current.gridBusy).toBe(false);
  });

  it("drops a delayed community response after the grid is disabled and reloaded", async () => {
    let finish: ((value: Awaited<ReturnType<typeof setCommunityReview>>) => void) | undefined;
    vi.mocked(setCommunityReview).mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    const { result } = renderHook(() => useGridReview());
    await act(async () => { await result.current.setGridReviewMode(true, { keepView: true }); });
    act(() => result.current.onSelectGridSection(sections.features[1].properties!));
    await act(async () => { void result.current.onFlagCommunity(); });
    await act(async () => { await result.current.setGridReviewMode(false); });
    await act(async () => { await result.current.setGridReviewMode(true, { keepView: true }); });
    await act(async () => { finish?.({ ok: true, result: { cell_id: "r1c2", community_status: "flagged" } }); });
    expect(result.current.gridCommunityStatus("r1c2")).toBeNull();
    expect(result.current.gridSummary?.community_flagged ?? 0).toBe(0);
  });
});
