import { describe, expect, it } from "vitest";
import { mergeDetectionStats, type DetectionStats } from "./detectionsApi";

const full: DetectionStats = {
  pending: 3,
  confirmed: 100,
  rejected: 7,
  total: 110,
  candidate_missing: 42,
  pct_scanned: 31.5,
  scans: 12,
};

const light: DetectionStats = {
  pending: 4,
  confirmed: 101,
  rejected: 7,
  total: 112,
  candidate_missing: null,
  pct_scanned: null,
  scans: 13,
  light: true,
};

describe("mergeDetectionStats", () => {
  it("keeps the last known coverage numbers when a light poll arrives", () => {
    const merged = mergeDetectionStats(full, light);
    expect(merged?.confirmed).toBe(101);
    expect(merged?.candidate_missing).toBe(42);
    expect(merged?.pct_scanned).toBe(31.5);
  });

  it("lets a full response replace everything, including going back to null", () => {
    const cleared: DetectionStats = { ...full, candidate_missing: null };
    expect(mergeDetectionStats(full, cleared)?.candidate_missing).toBeNull();
  });

  it("holds the previous stats when a request fails", () => {
    expect(mergeDetectionStats(full, null)).toBe(full);
  });

  it("tolerates a light response with nothing cached yet", () => {
    const merged = mergeDetectionStats(null, light);
    expect(merged?.pct_scanned).toBeNull();
    expect(merged?.confirmed).toBe(101);
  });
});
