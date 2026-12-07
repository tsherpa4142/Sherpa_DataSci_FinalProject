/** Tests shared reviewer filters, polling, older pages, errors, and stale requests. */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import ReviewActivityPanel from "./ReviewActivityPanel";
import { fetchReviewActivity, type ReviewActivityEvent, type ReviewActivityPage } from "../lib/detectionsApi";

vi.mock("../lib/detectionsApi", () => ({ fetchReviewActivity: vi.fn() }));
const fetchActivity = vi.mocked(fetchReviewActivity);
const event = (id: string, actor = "Momi"): ReviewActivityEvent => ({
  id, actor, kind: "section", subject_id: "r1c2", action: "community_reviewed",
  created_at: "2026-10-20T19:00:00Z", from_status: null, to_status: "reviewed",
  reason: null, record_type: "latest",
});
const page = (events: ReviewActivityEvent[], next: ReviewActivityPage["next_cursor"] = null) => ({
  ok: true as const, page: { events, reviewers: ["Sherpa", "Momi", "human"], next_cursor: next },
});

beforeEach(() => {
  fetchActivity.mockReset();
  fetchActivity.mockResolvedValue(page([event("section:1")]));
});
afterEach(() => vi.useRealTimers());

it("shows every reviewer initially and requests the selected reviewer's shared records", async () => {
  render(<ReviewActivityPanel reviewerName="Sherpa" />);
  expect(await screen.findByRole("table", { name: "Shared review activity" })).toBeInTheDocument();
  const filter = screen.getByRole("combobox", { name: "Activity reviewer" });
  expect(filter).toHaveValue("");
  expect(within(filter).getByRole("option", { name: "Momi" })).toBeInTheDocument();
  fetchActivity.mockResolvedValue(page([event("building:2", "Sherpa")]));
  fireEvent.change(filter, { target: { value: "Sherpa" } });
  await screen.findByRole("cell", { name: "Sherpa" });
  expect(fetchActivity.mock.lastCall?.[0]?.actor).toBe("Sherpa");
});

it("checks for newly saved client changes every 15 seconds", async () => {
  vi.useFakeTimers();
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  fetchActivity.mockResolvedValueOnce(page([])).mockResolvedValue(page([event("section:new")]));
  render(<ReviewActivityPanel reviewerName="Sherpa" />);
  await act(async () => {});
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
  expect(screen.getByRole("cell", { name: "Momi" })).toBeInTheDocument();
  expect(fetchActivity).toHaveBeenCalledTimes(2);
});

it("groups Momi's legacy labels in one filter without changing the saved authors", async () => {
  fetchActivity.mockResolvedValue(page([event("legacy", "human"), event("pin", "unknown")]));
  render(<ReviewActivityPanel reviewerName="Sherpa" />);
  await screen.findByRole("table");
  const filter = screen.getByRole("combobox");
  expect(within(filter).getAllByRole("option", { name: "Momi" })).toHaveLength(1);
  fireEvent.change(filter, { target: { value: "Momi" } });
  await act(async () => {});
  expect(fetchActivity.mock.lastCall?.[0]?.actors).toEqual(["Momi", "human", "unknown"]);
  expect(fetchActivity.mock.lastCall?.[0]?.actor).toBeUndefined();
  expect(screen.getByTitle("Saved reviewer label: human")).toHaveTextContent("Momi");
  expect(screen.getByTitle("Saved reviewer label: unknown")).toHaveTextContent("Momi");
});

it("filters automated reviews using the original stored labels", async () => {
  const result = page([event("saved", "codex")]);
  result.page.reviewers = ["codex", "agent"];
  fetchActivity.mockResolvedValue(result);
  render(<ReviewActivityPanel reviewerName="Sherpa" />);
  await screen.findByRole("cell", { name: "Automated review" });
  const filter = screen.getByRole("combobox");
  expect(within(filter).getAllByRole("option", { name: "Automated review" })).toHaveLength(1);
  fireEvent.change(filter, { target: { value: "Automated review" } });
  await act(async () => {});
  expect(fetchActivity.mock.lastCall?.[0]?.actors).toEqual(["codex", "agent"]);
});

it("pauses live refresh for older pages and resumes when returning to latest", async () => {
  vi.useFakeTimers();
  const cursor = { time: "2026-10-20T19:00:00Z", key: "section:1" };
  fetchActivity.mockResolvedValueOnce(page([event("section:1")], cursor));
  render(<ReviewActivityPanel reviewerName="Sherpa" />);
  await act(async () => {});
  fetchActivity.mockResolvedValueOnce(page([event("section:older", "human")]));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Load older activity" })); });
  expect(fetchActivity.mock.lastCall?.[0]?.cursor).toEqual(cursor);
  expect(screen.getAllByRole("cell", { name: "Momi" })).toHaveLength(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(fetchActivity).toHaveBeenCalledTimes(2);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Refresh latest" })); });
  expect(fetchActivity).toHaveBeenCalledTimes(3);
  expect(screen.getAllByRole("cell", { name: "Momi" })).toHaveLength(1);
});

it("keeps the last successful page and reports a failed refresh", async () => {
  render(<ReviewActivityPanel reviewerName="Sherpa" />);
  await screen.findByRole("table");
  fetchActivity.mockResolvedValue({ ok: false, error: "API unreachable" });
  fireEvent.click(screen.getByRole("button", { name: "Refresh latest" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("API unreachable");
  expect(screen.getByRole("cell", { name: "Momi" })).toBeInTheDocument();
});

it("ignores an older response after the reviewer filter changes", async () => {
  let finish: (result: Awaited<ReturnType<typeof fetchReviewActivity>>) => void = () => {};
  fetchActivity.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  render(<ReviewActivityPanel reviewerName="Sherpa" />);
  fetchActivity.mockResolvedValue(page([event("new", "Sherpa")]));
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "Sherpa" } });
  await screen.findByRole("cell", { name: "Sherpa" });
  await act(async () => { finish(page([event("stale", "Momi")])); });
  expect(screen.queryByRole("cell", { name: "Momi" })).not.toBeInTheDocument();
});
