import { render } from "@testing-library/react";
import type { ComponentProps, ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

const map = {
  getBounds: () => ({
    getWest: () => -83.9,
    getSouth: () => 42.20,
    getEast: () => -83.7,
    getNorth: () => 42.35,
  }),
  getZoom: () => 13,
  getContainer: () => document.body,
  invalidateSize: () => {},
};

vi.mock("react-leaflet", () => ({
  MapContainer: ({ children }: { children: ReactNode }) => children,
  Pane: ({ children }: { children: ReactNode }) => children,
  Circle: () => null,
  CircleMarker: () => null,
  GeoJSON: () => null,
  Rectangle: () => null,
  TileLayer: () => null,
  ZoomControl: () => null,
  AttributionControl: () => null,
  useMap: () => map,
  useMapEvents: () => map,
}));
vi.mock("./map/MapNavigation", () => ({ FlyTo: () => null, FitBounds: () => null }));
vi.mock("./map/MapScale", () => ({ default: () => null }));
vi.mock("./map/StyledGeoJSON", () => ({ default: () => null }));

import FootprintMap from "./FootprintMap";

describe("ViewportWatcher", () => {
  it("reports the visible bounds as soon as the map mounts", () => {
    const onViewportChange = vi.fn();
    const props = {
      showCandidates: false,
      showScan: false,
      showConfirmed: false,
      candidates: null,
      scanResults: null,
      confirmed: null,
      scanCenter: [42.2808, -83.743] as [number, number],
      scanRadius: 100,
      candidatesVersion: 0,
      scanVersion: 0,
      confirmedVersion: 0,
      selectedId: null,
      mergeSelectedIds: [],
      focusedDetectionId: null,
      flyTarget: null,
      flyVersion: 0,
      onSelectCandidate: vi.fn(),
      onSelectDetection: vi.fn(),
      onSelectConfirmed: vi.fn(),
      onScanCenter: vi.fn(),
      onViewportChange,
    } satisfies ComponentProps<typeof FootprintMap>;
    render(<FootprintMap {...props} />);
    expect(onViewportChange).toHaveBeenCalledWith([-83.9, 42.20, -83.7, 42.35], 13);
  });
});
