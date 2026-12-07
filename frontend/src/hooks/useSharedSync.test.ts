/** useSharedSync — reacts to the other reviewer's edits, retries dropped syncs. */
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/detectionsApi", () => ({ fetchSyncState: vi.fn() }));

import { fetchSyncState } from "../lib/detectionsApi";
import { SHARED_SYNC_MS, useSharedSync } from "./useSharedSync";

const tokens = (detections: string, grid: string) => ({ detections, grid });

async function nextPoll() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(SHARED_SYNC_MS);
  });
}

describe("useSharedSync", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(fetchSyncState).mockReset();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("treats the first poll as a baseline, then refreshes only what moved", async () => {
    vi.mocked(fetchSyncState)
      .mockResolvedValueOnce(tokens("d1", "g1"))
      .mockResolvedValueOnce(tokens("d1", "g2"))
      .mockResolvedValue(tokens("d2", "g2"));
    const onDetectionsChanged = vi.fn();
    const onGridChanged = vi.fn();
    renderHook(() =>
      useSharedSync({ enabled: true, onDetectionsChanged, onGridChanged }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(onDetectionsChanged).not.toHaveBeenCalled();
    expect(onGridChanged).not.toHaveBeenCalled();

    await nextPoll();
    expect(onGridChanged).toHaveBeenCalledTimes(1);
    expect(onDetectionsChanged).not.toHaveBeenCalled();

    await nextPoll();
    expect(onDetectionsChanged).toHaveBeenCalledTimes(1);
    expect(onGridChanged).toHaveBeenCalledTimes(1);

    await nextPoll();
    expect(onDetectionsChanged).toHaveBeenCalledTimes(1);
  });

  it("retries a change whose sync was dropped instead of skipping it", async () => {
    vi.mocked(fetchSyncState)
      .mockResolvedValueOnce(tokens("d1", "g1"))
      .mockResolvedValue(tokens("d1", "g2"));
    const onGridChanged = vi
      .fn()
      .mockResolvedValueOnce(false)
      .mockResolvedValue(true);
    renderHook(() =>
      useSharedSync({
        enabled: true,
        onDetectionsChanged: vi.fn(),
        onGridChanged,
      }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    await nextPoll();
    await nextPoll();
    await nextPoll();
    expect(onGridChanged).toHaveBeenCalledTimes(2);
  });

  it("does not poll while the API is down", async () => {
    renderHook(() =>
      useSharedSync({
        enabled: false,
        onDetectionsChanged: vi.fn(),
        onGridChanged: vi.fn(),
      }),
    );
    await nextPoll();
    expect(fetchSyncState).not.toHaveBeenCalled();
  });

  it("keeps polling and retries when applying a collaborator's edit throws", async () => {
    vi.mocked(fetchSyncState)
      .mockResolvedValueOnce(tokens("d1", "g1"))
      .mockResolvedValue(tokens("d2", "g1"));
    const onDetectionsChanged = vi
      .fn()
      .mockRejectedValueOnce(new Error("temporary outage"))
      .mockResolvedValue(true);
    renderHook(() =>
      useSharedSync({
        enabled: true,
        onDetectionsChanged,
        onGridChanged: vi.fn(),
      }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    await nextPoll();
    await nextPoll();
    await nextPoll();
    expect(onDetectionsChanged).toHaveBeenCalledTimes(2);
    expect(fetchSyncState).toHaveBeenCalledTimes(4);
  });

  it("refreshes after the startup baseline and retries a dropped initial snapshot", async () => {
    vi.mocked(fetchSyncState).mockResolvedValue(
      tokens("already-changed", "g1"),
    );
    const onDetectionsChanged = vi
      .fn()
      .mockResolvedValueOnce(false)
      .mockResolvedValue(true);
    const onGridChanged = vi.fn();
    renderHook(() =>
      useSharedSync({
        enabled: true,
        initialRefresh: true,
        onDetectionsChanged,
        onGridChanged,
      }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(onDetectionsChanged).toHaveBeenCalledTimes(1);
    await nextPoll();
    await nextPoll();
    expect(onDetectionsChanged).toHaveBeenCalledTimes(2);
    expect(onGridChanged).toHaveBeenCalledTimes(1);
  });
});
