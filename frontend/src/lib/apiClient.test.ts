import { describe, expect, it, vi, afterEach } from "vitest";

import { humanizeApiError, apiFetch, connection } from "./apiClient";

describe("humanizeApiError", () => {
  it("collapses password-auth multi-attempt dumps", () => {
    const raw = `connection failed: connection to server at "15.156.188.226", port 5432 failed: FATAL:  password authentication failed for user "postgres"
Multiple connection attempts failed. All failures were:
- host: 'aws-0-ca-central-1.pooler.supabase.com', port: 5432, hostaddr: '15.156.188.226': FATAL: password authentication failed for user "postgres"
- host: 'aws-0-ca-central-1.pooler.supabase.com', port: 5432, hostaddr: '15.156.180.136': FATAL: password authentication failed for user "postgres"`;
    const msg = humanizeApiError(raw);
    expect(msg.toLowerCase()).toContain("password authentication failed");
    expect(msg.toLowerCase()).toMatch(/db:start|npm run dev/);
    expect(msg).not.toContain("15.156.188.226");
    expect(msg).not.toContain("Multiple connection attempts");
  });

  it("explains a browser network failure", () => {
    expect(humanizeApiError("TypeError: Load failed")).toContain("review API");
    expect(humanizeApiError("TypeError: Failed to fetch")).toContain("review API");
  });

  it("leaves short unrelated messages alone", () => {
    expect(humanizeApiError("bbox must have west < east")).toBe(
      "bbox must have west < east",
    );
  });
});

afterEach(() => vi.unstubAllGlobals());
it("does not report a read-only import snapshot or queued paint as a saved edit", async () => {
  connection.lastSaved = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
  await apiFetch("/api/detections/import-check", { method: "POST" });
  expect(connection.lastSaved).toBe(0);
  await apiFetch("/api/jobs/paint", { method: "POST" });
  expect(connection.lastSaved).toBe(0);
  await apiFetch("/api/detections/42/confirm", { method: "POST" });
  expect(connection.lastSaved).toBeGreaterThan(0);
  expect(connection.pending).toBe(0);
});
it("aborting a stale area request does not claim a connection outage", async () => {
  connection.offline = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      throw new DOMException("Cancelled", "AbortError");
    }),
  );
  await expect(apiFetch("/api/detections/table")).rejects.toThrow("Cancelled");
  expect(connection.offline).toBe(false);
});
