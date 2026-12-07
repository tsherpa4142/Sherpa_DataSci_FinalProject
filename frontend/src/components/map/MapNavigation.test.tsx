import { render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
const map = vi.hoisted(() => ({ flyTo: vi.fn(), flyToBounds: vi.fn(), getZoom: () => 16 }));
vi.mock("react-leaflet", () => ({ useMap: () => map }));
import { FlyTo, FitBounds } from "./MapNavigation";

beforeEach(() => vi.clearAllMocks());

describe("explicit map navigation", () => {
  it("does not zoom on initial load or building selection, but still supports explicit jumps", () => {
    const { rerender } = render(<FlyTo target={null} version={0} />);
    rerender(<FlyTo target={[21, -83.7]} version={0} />);
    rerender(<FlyTo target={[42.25, -83.8]} version={0} />);
    expect(map.flyTo).not.toHaveBeenCalled();
    rerender(<FlyTo target={[42.25, -83.8]} version={1} />);
    expect(map.flyTo).toHaveBeenCalledOnce();
    rerender(<FlyTo target={[42.35, -83.9]} version={1} />);
    expect(map.flyTo).toHaveBeenCalledOnce();
  });

  it("keeps the view fixed when selecting another grid cell", () => {
    const { rerender } = render(<FitBounds target={null} version={0} />);
    rerender(<FitBounds target={[[21, -83.7], [22, -82.7]]} version={1} />);
    expect(map.flyToBounds).toHaveBeenCalledOnce();
    rerender(<FitBounds target={[[22, -82.7], [23, -155]]} version={1} />);
    expect(map.flyToBounds).toHaveBeenCalledOnce();
    rerender(<FitBounds target={[[22, -82.7], [23, -155]]} version={2} />);
    expect(map.flyToBounds).toHaveBeenCalledTimes(2);
  });

  it("does not replay a blocked navigation when switching layers", () => {
    const { rerender } = render(<FlyTo target={null} version={0} />);
    rerender(<FlyTo target={null} version={1} />);
    rerender(<FlyTo target={[21, -83.7]} version={1} />);
    expect(map.flyTo).not.toHaveBeenCalled();
  });
});
