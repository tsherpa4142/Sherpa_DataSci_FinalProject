import { render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AREAS } from "./areas";

const viewportGate = vi.hoisted(() => ({ reported: false }));

vi.mock("./components/FootprintMap", () => ({
  default: (props: {
    onViewportChange?: (bbox: [number, number, number, number], zoom: number) => void;
  }) => {
    if (!viewportGate.reported) {
      viewportGate.reported = true;
      props.onViewportChange?.([-83.9, 42.15, -83.7, 42.35], 13);
    }
    return <div data-testid="map" />;
  },
}));
vi.mock("./agent/AgentPanel", () => ({ default: () => null }));
vi.mock("./lib/scanApi", () => ({ runScan: vi.fn(), undoScan: vi.fn() }));

import App from "./App";

function urlsOf(fetchMock: ReturnType<typeof vi.fn>): string[] {
  return fetchMock.mock.calls.map((call) => String(call[0]));
}

describe("workspace boot", () => {
  beforeEach(() => {
    viewportGate.reported = false;
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("loads light stats and skips the amber grid until that layer is shown", async () => {
    vi.stubGlobal("matchMedia", () => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    const fetchMock = vi.fn(async (input: string | URL | Request) => {
      const url = String(input);
      let body: unknown = {};
      if (url.includes("/health")) {
        body = { database_target: { kind: "shared", label: "Test database", writes_allowed: true } };
      } else if (url.includes("/detection-stats")) {
        body = {
          confirmed: 12,
          pending: 3,
          rejected: 0,
          total: 15,
          candidate_missing: null,
          pct_scanned: null,
          scans: 1,
          light: true,
        };
      } else if (url.includes("/detections/summary")) {
        body = { rows: [], count: 0 };
      } else if (url.includes("/detections?")) {
        body = { type: "FeatureCollection", features: [] };
      } else if (url.includes("/sync-state")) {
        body = { detections: "t", grid: "t" };
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <MemoryRouter initialEntries={["/ann_arbor"]}>
        <App area={AREAS.ann_arbor} />
      </MemoryRouter>
    );

    await waitFor(() => {
      const urls = urlsOf(fetchMock);
      expect(urls.some((url) => url.includes("/detection-stats?light=1"))).toBe(true);
      expect(urls.some((url) => url.includes("/detections/summary?status=pending"))).toBe(true);
    });
    const urls = urlsOf(fetchMock);
    expect(urls.some((url) => /\/detection-stats(\?|$)/.test(url) && !url.includes("light=1"))).toBe(false);
    expect(urls.some((url) => url.includes("/grid-review/with-buildings"))).toBe(false);
    const confirmed = urls.filter((url) => url.includes("/detections?") && url.includes("status=confirmed"));
    expect(confirmed.length).toBeGreaterThan(0);
    expect(confirmed.every((url) => !url.includes("bbox="))).toBe(true);
  });

  it("requests viewport polygons when the city is past the layer limit", async () => {
    vi.stubGlobal("matchMedia", () => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    const fetchMock = vi.fn(async (input: string | URL | Request) => {
      const url = String(input);
      let body: unknown = {};
      if (url.includes("/health")) {
        body = { database_target: { kind: "shared", label: "Test database", writes_allowed: true } };
      } else if (url.includes("/detection-stats")) {
        body = {
          confirmed: 5000,
          pending: 4500,
          rejected: 0,
          total: 9500,
          candidate_missing: null,
          pct_scanned: null,
          scans: 1,
          light: true,
        };
      } else if (url.includes("/detections/summary")) {
        body = { rows: [], count: 0 };
      } else if (url.includes("/detections?")) {
        body = { type: "FeatureCollection", features: [] };
      } else if (url.includes("/sync-state")) {
        body = { detections: "t", grid: "t" };
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <MemoryRouter initialEntries={["/ann_arbor"]}>
        <App area={AREAS.ann_arbor} />
      </MemoryRouter>
    );

    await waitFor(() => {
      const urls = urlsOf(fetchMock);
      const confirmed = urls.filter((url) => url.includes("status=confirmed"));
      expect(confirmed.some((url) => url.includes("bbox="))).toBe(true);
    });
  });
});
