/**
 * Regression tests for the one hydrate behaviour that costs a reviewer work:
 * a failed pending fetch must not be read as "the database is empty".
 */
import { act, renderHook } from "@testing-library/react";
import type { Feature, FeatureCollection } from "geojson";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/detectionsApi", () => ({
  fetchDetections: vi.fn(),
  fetchDetectionSummaries: vi.fn(),
  decideDetection: vi.fn(async () => true),
  decideBatch: vi.fn(async () => true),
}));

import { fetchDetectionSummaries, fetchDetections } from "../lib/detectionsApi";
import type { QueueRow } from "../types";
import { useReviewQueue, type UseReviewQueueDeps } from "./useReviewQueue";

function pendingFeature(id: number): Feature {
  return {
    type: "Feature",
    properties: { id, lat: 42.25, lng: -83.7, confidence: 0.5, area_m2: 90, model: "sam3" },
    geometry: { type: "Point", coordinates: [-83.7, 42.25] },
  };
}

function collection(ids: number[]): FeatureCollection {
  return { type: "FeatureCollection", features: ids.map(pendingFeature) };
}

function summaryRows(ids: number[]): QueueRow[] {
  return ids.map((id) => ({
    id,
    lat: 42.25,
    lng: -83.7,
    confidence: 0.5,
    area_m2: 90,
    model: "sam3",
  }));
}

function deps(): UseReviewQueueDeps {
  return {
    scheduleDetectionRefresh: vi.fn(),
    setStatusMessage: vi.fn(),
    bumpScanVersion: vi.fn(),
    showScanLayer: vi.fn(),
    clearFlyOverride: vi.fn(),
    busy: false,
  };
}

describe("hydratePendingQueue", () => {
  it("selects a building without requesting camera movement", () => {
    const { result } = renderHook(() => useReviewQueue(deps()));
    act(() => result.current.applyPendingFeatures([pendingFeature(1), pendingFeature(2)]));
    act(() => { result.current.focusDetectionId(2, { fly: false }); });
    expect(result.current.focused?.id).toBe(2);
    expect(result.current.flyVersion).toBe(0);
    act(() => { result.current.focusDetectionId(1); });
    expect(result.current.focused?.id).toBe(1);
    expect(result.current.flyVersion).toBe(1);
  });

  beforeEach(() => {
    vi.mocked(fetchDetections).mockReset();
    vi.mocked(fetchDetectionSummaries).mockReset();
  });

  it("keeps the queue and this session's verdicts when the fetch fails", async () => {
    vi.mocked(fetchDetectionSummaries).mockResolvedValueOnce(summaryRows([1, 2]));
    vi.mocked(fetchDetections).mockResolvedValueOnce(collection([1, 2]));
    const { result } = renderHook(() => useReviewQueue(deps()));

    await act(async () => {
      await result.current.hydratePendingQueue();
    });
    act(() => {
      result.current.setDecisions({ 1: "confirmed" });
    });
    expect(result.current.queue).toHaveLength(2);

    vi.mocked(fetchDetectionSummaries).mockResolvedValueOnce(null);
    await act(async () => {
      await result.current.hydratePendingQueue();
    });

    expect(result.current.queue).toHaveLength(2);
    expect(result.current.scanFeatures).toHaveLength(2);
    expect(result.current.decisions).toEqual({ 1: "confirmed" });
  });

  it("still clears the queue when the API really reports nothing pending", async () => {
    vi.mocked(fetchDetectionSummaries).mockResolvedValueOnce(summaryRows([1, 2]));
    vi.mocked(fetchDetections).mockResolvedValueOnce(collection([1, 2]));
    const { result } = renderHook(() => useReviewQueue(deps()));
    await act(async () => {
      await result.current.hydratePendingQueue();
    });

    vi.mocked(fetchDetectionSummaries).mockResolvedValueOnce(summaryRows([]));
    vi.mocked(fetchDetections).mockResolvedValueOnce(collection([]));
    await act(async () => {
      await result.current.hydratePendingQueue();
    });

    expect(result.current.queue).toHaveLength(0);
    expect(result.current.scanResults).toBeNull();
  });
});
