import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import type { Feature } from "geojson";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AREAS } from "./areas";

vi.mock("./components/FootprintMap", () => ({
  default: (props: {
    mergeSelectedIds: number[];
    gridSelectEnabled: boolean;
    onSelectDetection: (p: { id: number }, opts?: { shiftKey: boolean }) => void;
    onSelectConfirmed: (p: { id: number }, opts?: { shiftKey: boolean }) => void;
    onScanCenter: (lat: number, lng: number) => void;
  }) => <div>
    <output data-testid="selected">{JSON.stringify(props.mergeSelectedIds)}</output>
    <button onClick={(e) => props.gridSelectEnabled
      ? props.onScanCenter(42.2808, -83.743)
      : props.onSelectDetection({ id: 101 }, { shiftKey: e.shiftKey })}>Pending footprint</button>
    <button onClick={(e) => props.gridSelectEnabled
      ? props.onScanCenter(42.2808, -83.743)
      : props.onSelectDetection({ id: 102 }, { shiftKey: e.shiftKey })}>Second pending footprint</button>
    <button onClick={(e) => props.gridSelectEnabled
      ? props.onScanCenter(42.2808, -83.7197)
      : props.onSelectConfirmed({ id: 201 }, { shiftKey: e.shiftKey })}>Confirmed footprint</button>
    <button onClick={(e) => props.gridSelectEnabled
      ? props.onScanCenter(42.2808, -83.7197)
      : props.onSelectConfirmed({ id: 202 }, { shiftKey: e.shiftKey })}>Second confirmed footprint</button>
    <button onClick={(e) => props.gridSelectEnabled
      ? props.onScanCenter(42.2808, -83.743)
      : props.onSelectConfirmed({ id: 101 }, { shiftKey: e.shiftKey })}>Saved confirmed footprint</button>
    <button onClick={() => props.onScanCenter(42.2808, -83.743)}>Empty map</button>
  </div>,
}));
vi.mock("./agent/AgentPanel", () => ({ default: () => null }));
vi.mock("./lib/scanApi", () => ({ runScan: vi.fn(), undoScan: vi.fn() }));
vi.mock("./lib/detectionsApi", async (importOriginal) => ({
  ...await importOriginal<typeof import("./lib/detectionsApi")>(),
  paintAt: vi.fn(),
  saveManualDetection: vi.fn(),
}));

import App from "./App";
import { runScan } from "./lib/scanApi";
import { paintAt, saveManualDetection } from "./lib/detectionsApi";

const footprint: Feature = {
  type: "Feature",
  properties: { id: 101, status: "pending", area_m2: 100, lat: 42.2808, lng: -83.743 },
  geometry: { type: "Polygon", coordinates: [[[-83.743, 42.2808], [-83.7199, 42.2808], [-83.7199, 42.280801], [-83.743, 42.2808]]] },
};

describe("footprint selection after CV tools", () => {
  let pending: Feature[];
  let createdConfirmed: Feature[];

  beforeEach(() => {
    pending = [];
    createdConfirmed = [];
    vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
    vi.stubGlobal("fetch", vi.fn(async (input: string | URL | Request) => {
      const url = String(input);
      let body: unknown = { type: "FeatureCollection", features: [] };
      if (url.includes("/health")) body = { database_target: { kind: "shared", label: "Test database", writes_allowed: true } };
      else if (url.includes("/detection-stats")) body = { confirmed: 2 + createdConfirmed.length, pending: pending.length, rejected: 0 };
      else if (url.includes("/detections?")) body = { type: "FeatureCollection", features: url.includes("status=pending") ? pending : [...[201, 202].map(id => ({ ...footprint, properties: { id, status: "confirmed" } })), ...createdConfirmed] };
      else if (url.includes("/grid-review/sections")) body = { type: "FeatureCollection", features: [
        { ...footprint, properties: { id: "building-cell", status: "pending", west: -83.7198, south: 42.27, east: -83.7192, north: 42.29 } },
        { ...footprint, properties: { id: "test-cell", status: "pending", west: -83.75, south: 42.27, east: -83.7199, north: 42.29 } },
      ] };
      else if (url.includes("/grid-review/summary")) body = { total: 2, pending: 2, complete: 0 };
      else if (url.includes("/sync-state")) body = { detections: "test", grid: "test" };
      else if (url.includes("/jobs")) body = { jobs: [] };
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }));
    vi.mocked(runScan).mockImplementation(async () => {
      createdConfirmed = [{ ...footprint, properties: { ...footprint.properties, status: "confirmed" } }];
      return { ok: true, features: { type: "FeatureCollection", features: createdConfirmed }, count: 1 };
    });
    vi.mocked(paintAt).mockResolvedValue({ ok: true, feature: footprint, candidates: 1 });
    vi.mocked(saveManualDetection).mockImplementation(async () => {
      createdConfirmed = [{ ...footprint, properties: { ...footprint.properties, status: "confirmed" } }];
      return { ok: true, feature: createdConfirmed[0] };
    });
  });

  afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); });

  async function setup() {
    const user = userEvent.setup();
    render(<MemoryRouter initialEntries={["/ann_arbor"]}><App area={AREAS.ann_arbor} /></MemoryRouter>);
    await screen.findByText(/Ann Arbor Footprints/);
    return user;
  }

  it("Point opens footprint editing and has no GPS controls", async () => {
    const user = await setup();
    await user.click(screen.getByRole("radio", { name: "Point" }));
    expect(screen.getByRole("button", { name: "Edit footprints: ON" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Copy GPS" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Pending footprint" }));
    expect(screen.getByTestId("selected")).toHaveTextContent("[101]");
    await user.keyboard("{Shift>}");
    await user.click(screen.getByRole("button", { name: "Confirmed footprint" }));
    await user.keyboard("{/Shift}");
    expect(screen.getByTestId("selected")).toHaveTextContent("[101,201]");
    await user.keyboard("{Shift>}");
    await user.click(screen.getByRole("button", { name: "Pending footprint" }));
    await user.keyboard("{/Shift}");
    expect(screen.getByTestId("selected")).toHaveTextContent("[201]");
  });

  it("selects a green cell and returns it to purple from the right-hand editor", async () => {
    const fixtureFetch = fetch;
    const requests: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/grid-review/sections") && init?.method === "POST") {
        requests.push(url);
        return new Response(JSON.stringify({
          cell_id: "test-cell", status: "complete", reviewer: "codex",
          completed_at: "2026-10-09T18:00:00Z", next_id: null, next_bbox: null, done: true,
        }));
      }
      const response = await fixtureFetch(input, init);
      if (!url.includes("/grid-review/sections")) return response;
      const body = await response.json();
      for (const feature of body.features) {
        feature.properties.status = "complete";
        feature.properties.reviewer = "Sherpa";
      }
      return new Response(JSON.stringify(body));
    }));
    const user = await setup();
    await user.click(screen.getByRole("radio", { name: "Select" }));
    await screen.findByText("No cell selected");
    await user.click(screen.getByRole("button", { name: "Empty map" }));
    await screen.findByText("test-cell · complete");
    await user.click(screen.getByRole("button", { name: "Open section actions" }));
    const editor = within(screen.getByRole("complementary", { name: "Edit footprints" }));
    const actions = within(editor.getByRole("region", { name: "Section review actions" }));
    expect(actions.getByRole("button", { name: "Mark Section Complete" })).toBeDisabled();
    const markAi = actions.getByRole("button", { name: "Mark automated review → purple" });
    expect(markAi).toBeEnabled();
    await user.click(markAi);
    await screen.findByText("test-cell · Automated review — awaiting your check");
    expect(markAi).toBeDisabled();
    expect(actions.getByRole("button", { name: "Approve → green" })).toBeEnabled();
    expect(requests).toEqual(["/api/grid-review/sections/test-cell/ai-reviewed?scope=scanned"]);
  });

  it("enables merge for two pending footprints and replaces the selection on a plain click", async () => {
    pending = [footprint, { ...footprint, properties: { ...footprint.properties, id: 102 } }];
    const user = await setup();
    await user.click(screen.getByRole("tab", { name: "Scan" }));
    await user.click(screen.getByRole("radio", { name: "Point" }));
    await user.click(screen.getByRole("button", { name: "Pending footprint" }));
    await user.keyboard("{Shift>}");
    await user.click(screen.getByRole("button", { name: "Second pending footprint" }));
    await user.keyboard("{/Shift}");
    expect(screen.getByRole("button", { name: "Merge 2 into one" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Delete" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Confirmed footprint" }));
    expect(screen.getByTestId("selected")).toHaveTextContent("[201]");
    expect(screen.getByRole("button", { name: "Select 2+ to merge" })).toBeDisabled();
  });

  it.each(["Square", "Paint now", "Points"])("selects a saved confirmed footprint after %s, then extends the selection", async (tool) => {
    const user = await setup();
    await user.click(screen.getByRole("radio", { name: tool }));
    if (tool === "Square") {
      await user.click(screen.getByRole("button", { name: "Scan square" }));
    } else {
      await user.click(screen.getByRole("button", { name: "Empty map" }));
      if (tool === "Points") {
        await user.click(screen.getByRole("button", { name: /Run/ }));
      }
    }
    await waitFor(() => expect(createdConfirmed).toHaveLength(1));
    expect(pending).toHaveLength(0);
    // Let hydration and layer refresh finish before the reviewer clicks.
    await act(async () => {});
    await user.click(screen.getByRole("button", { name: "Edit footprints: OFF" }));
    await user.click(screen.getByRole("button", { name: "Saved confirmed footprint" }));
    expect(screen.getByTestId("selected")).toHaveTextContent("[101]");
    await user.keyboard("{Shift>}");
    await user.click(screen.getByRole("button", { name: "Confirmed footprint" }));
    await user.keyboard("{/Shift}");
    expect(screen.getByTestId("selected")).toHaveTextContent("[101,201]");
    expect(runScan).toHaveBeenCalledTimes(tool === "Square" ? 1 : 0);
    expect(paintAt).toHaveBeenCalledTimes(tool === "Square" ? 0 : 1);
  });

  it.each(["Paint now", "Points"])("edits confirmed buildings with Select active after %s, and resumes grid picking when editing closes", async (tool) => {
    const user = await setup();
    await user.click(screen.getByRole("radio", { name: tool }));
    await user.click(screen.getByRole("button", { name: "Empty map" }));
    if (tool === "Points") {
      await user.click(await screen.findByRole("button", { name: "Run" }));
    }
    await waitFor(() => expect(createdConfirmed).toHaveLength(1));
    await act(async () => {});
    await user.click(screen.getByRole("tab", { name: "Scan" }));
    await user.click(screen.getByRole("radio", { name: "Select" }));
    await waitFor(() => expect(screen.queryByText(/Loading scanned-cell grid/)).not.toBeInTheDocument());

    // Grid selection owns building clicks until the reviewer opens editing.
    await user.click(screen.getByRole("button", { name: "Confirmed footprint" }));
    expect(screen.getByTestId("selected")).toHaveTextContent("[]");
    expect(screen.getByText(/building-cell · pending/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Edit footprints: OFF" }));
    await user.click(screen.getByRole("button", { name: "Saved confirmed footprint" }));
    expect(screen.getByTestId("selected")).toHaveTextContent("[101]");
    await user.click(screen.getByRole("button", { name: "Confirmed footprint" }));
    expect(screen.getByTestId("selected")).toHaveTextContent("[201]");
    expect(screen.getByRole("button", { name: "Delete" })).toBeEnabled();
    await user.keyboard("{Shift>}");
    await user.click(screen.getByRole("button", { name: "Second confirmed footprint" }));
    await user.keyboard("{/Shift}");
    expect(screen.getByTestId("selected")).toHaveTextContent("[201,202]");
    expect(screen.getByRole("button", { name: "Merge 2 into one" })).toBeEnabled();
    await user.keyboard("{Shift>}");
    await user.click(screen.getByRole("button", { name: "Second confirmed footprint" }));
    await user.keyboard("{/Shift}");
    expect(screen.getByTestId("selected")).toHaveTextContent("[201]");

    await user.click(screen.getByRole("button", { name: "Clear selection" }));
    await user.click(screen.getByRole("button", { name: "Empty map" }));
    expect(screen.getByTestId("selected")).toHaveTextContent("[]");
    expect(screen.getByText(/test-cell · pending/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Close footprint editor" }));
    await user.click(screen.getByRole("button", { name: "Confirmed footprint" }));
    expect(screen.getByTestId("selected")).toHaveTextContent("[]");
    expect(screen.getByText(/building-cell · pending/)).toBeVisible();
    expect(paintAt).toHaveBeenCalledTimes(1);
  });
});
