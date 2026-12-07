import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { useSidebarMode } from "./useSidebarMode";

describe("useSidebarMode", () => {
  it("starts on Scan, because that is the only thing to do with an empty queue", () => {
    const { result } = renderHook(() => useSidebarMode(0));
    expect(result.current.mode).toBe("scan");
  });

  it("moves to Review by itself when scan results arrive", () => {
    const { result, rerender } = renderHook(({ n }) => useSidebarMode(n), {
      initialProps: { n: 0 },
    });
    rerender({ n: 12 });
    expect(result.current.mode).toBe("review");
  });

  it("does not yank the reviewer back when the queue merely changes size", () => {
    const { result, rerender } = renderHook(({ n }) => useSidebarMode(n), {
      initialProps: { n: 5 },
    });
    act(() => result.current.setMode("layers"));
    rerender({ n: 4 });
    rerender({ n: 3 });
    expect(result.current.mode).toBe("layers");
  });

  it("switches again once a queue is finished and a new scan lands", () => {
    const { result, rerender } = renderHook(({ n }) => useSidebarMode(n), {
      initialProps: { n: 3 },
    });
    act(() => result.current.setMode("scan"));
    rerender({ n: 0 });
    expect(result.current.mode).toBe("scan");
    rerender({ n: 8 });
    expect(result.current.mode).toBe("review");
  });

  it("respects an explicit choice made while the queue is already populated", () => {
    const { result } = renderHook(() => useSidebarMode(4));
    act(() => result.current.setMode("layers"));
    expect(result.current.mode).toBe("layers");
  });
});
