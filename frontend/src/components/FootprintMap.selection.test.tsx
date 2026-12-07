import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps, ReactNode } from "react";
import type { LeafletMouseEvent } from "leaflet";
import { describe, expect, it, vi } from "vitest";
import type { StyledGeoJSONProps } from "./map/StyledGeoJSON";

const events = vi.hoisted(() => ({
  click: null as LeafletMouseEvent | null,
}));

vi.mock("react-leaflet", () => ({
  MapContainer: ({ children }: { children: ReactNode }) => children,
  Pane: ({ children, name, style }: { children: ReactNode; name: string; style: React.CSSProperties }) => <div data-testid={`pane-${name}`} style={style}>{children}</div>,
  Circle: () => null,
  CircleMarker: () => null,
  GeoJSON: () => null,
  Rectangle: () => null,
  TileLayer: () => null,
  ZoomControl: () => null,
  AttributionControl: () => null,
  useMap: () => ({ getContainer: () => document.body, invalidateSize: () => {} }),
  useMapEvents: () => {},
}));
vi.mock("./map/MapNavigation", () => ({ FlyTo: () => null, FitBounds: () => null }));
vi.mock("./map/MapScale", () => ({ default: () => null }));
vi.mock("./map/StyledGeoJSON", () => ({
  default: ({ data, onFeatureClick, pane }: StyledGeoJSONProps) => (
    <button onClick={() => onFeatureClick?.(data!.features[0], events.click!)}>{pane}:{data!.features[0].properties!.status}</button>
  ),
}));

import FootprintMap from "./FootprintMap";

function setup(gridSelectEnabled = false, status: Record<number, "rejected"> = {}) {
  const onSelectDetection = vi.fn();
  const onSelectConfirmed = vi.fn();
  const onScanCenter = vi.fn();
  const features = { type: "FeatureCollection" as const, features: [{
    type: "Feature" as const,
    properties: { id: 101, status: "pending" },
    geometry: { type: "Polygon" as const, coordinates: [] },
  }] };
  const props: ComponentProps<typeof FootprintMap> = {
    showCandidates: false, showScan: true, showConfirmed: true,
    candidates: null, scanResults: features, confirmed: { ...features, features: [{ ...features.features[0], properties: { id: 101, status: "confirmed" } }] },
    scanCenter: [42.2808, -83.743], scanRadius: 100,
    candidatesVersion: 0, scanVersion: 1, confirmedVersion: 1,
    selectedId: null, mergeSelectedIds: [], focusedDetectionId: null,
    flyTarget: null, flyVersion: 0, gridSelectEnabled,
    detectionStatusById: status,
    paintPreview: features.features[0], paintClick: [42.2808, -83.743],
    onSelectCandidate: vi.fn(), onSelectDetection, onSelectConfirmed, onScanCenter,
  };
  events.click = {
    originalEvent: new MouseEvent("click", { shiftKey: true }),
    latlng: { lat: 42.2808, lng: -83.743 },
  } as LeafletMouseEvent;
  render(<FootprintMap {...props} />);
  return { onSelectDetection, onSelectConfirmed, onScanCenter };
}

describe("footprint click routing", () => {
  it("keeps preview canvases from intercepting the shared footprint canvas", () => {
    setup();
    expect(screen.getByTestId("pane-paint-preview")).toHaveStyle({ pointerEvents: "none" });
    expect(screen.getAllByRole("button", { name: /^review-buildings:/ })).toHaveLength(2);
  });

  it.each(["pending", "confirmed"])("stops %s clicks reaching paint/point placement while preserving Shift", async (status) => {
    const user = userEvent.setup();
    const { onSelectDetection, onSelectConfirmed, onScanCenter } = setup();
    await user.click(screen.getByRole("button", { name: `review-buildings:${status}` }));
    // This is the marker Leaflet actually checks before forwarding a Canvas
    // path click to the map. Native stopPropagation alone never sets it.
    expect((events.click!.originalEvent as MouseEvent & { _stopped?: boolean })._stopped).toBe(true);
    const selected = status === "pending" ? onSelectDetection : onSelectConfirmed;
    expect(selected).toHaveBeenCalledWith({ id: 101, status }, { shiftKey: true });
    expect(onScanCenter).not.toHaveBeenCalled();
  });

  it.each(["pending", "confirmed"])("keeps Select-cell working over %s", async (status) => {
    const user = userEvent.setup();
    const { onSelectDetection, onSelectConfirmed, onScanCenter } = setup(true);
    await user.click(screen.getByRole("button", { name: `review-buildings:${status}` }));
    expect(onScanCenter).toHaveBeenCalledExactlyOnceWith(42.2808, -83.743);
    expect(onSelectDetection).not.toHaveBeenCalled();
    expect(onSelectConfirmed).not.toHaveBeenCalled();
  });

  it("ignores rejected footprint hits", async () => {
    const user = userEvent.setup();
    const { onSelectDetection } = setup(false, { 101: "rejected" });
    await user.click(screen.getByRole("button", { name: "review-buildings:pending" }));
    expect(onSelectDetection).not.toHaveBeenCalled();
  });
});
