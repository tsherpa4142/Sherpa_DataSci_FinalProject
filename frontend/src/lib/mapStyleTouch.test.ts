import { describe, expect, it } from "vitest";
import { computeScanStyleTouchIds } from "./mapStyleTouch";

describe("computeScanStyleTouchIds", () => {
  it("touches merge delta (current ∪ previous) when selection changes", () => {
    const ids = computeScanStyleTouchIds({
      focusedDetectionId: 1,
      prevFocusId: 1,
      detectionStatusById: {},
      prevStatusById: {},
      mergeSelectedIds: [1, 2],
      prevMergeSelectedIds: [1, 9],
      mergeChanged: true,
    });
    expect(ids?.sort((a, b) => a - b)).toEqual([1, 2, 9]);
  });

  it("touches focus, previous focus, and changed verdicts only", () => {
    const ids = computeScanStyleTouchIds({
      focusedDetectionId: 3,
      prevFocusId: 2,
      detectionStatusById: { 1: "confirmed", 5: "rejected" },
      prevStatusById: { 1: "confirmed" },
      mergeSelectedIds: [],
      mergeChanged: false,
    });
    expect(ids?.sort((a, b) => a - b)).toEqual([2, 3, 5]);
  });
});
