/** Checks that the map scale bar is metric and sits at the bottom-left. */
import { render } from "@testing-library/react";
import { expect, it, vi } from "vitest";

const scaleControl = vi.hoisted(() => {
  const api = {
    addTo: vi.fn(),
    remove: vi.fn(),
    scale: vi.fn(),
  };
  api.scale.mockImplementation(() => api);
  return api;
});

vi.mock("leaflet", () => ({
  default: { control: { scale: scaleControl.scale } },
}));
vi.mock("react-leaflet", () => ({ useMap: () => ({}) }));

import MapScale from "./MapScale";

it("adds a metric scale bar at the bottom-left and removes it on unmount", () => {
  const { unmount } = render(<MapScale />);
  expect(scaleControl.scale).toHaveBeenCalledWith({
    position: "bottomleft",
    metric: true,
    imperial: false,
  });
  expect(scaleControl.addTo).toHaveBeenCalledOnce();
  unmount();
  expect(scaleControl.remove).toHaveBeenCalledOnce();
});
