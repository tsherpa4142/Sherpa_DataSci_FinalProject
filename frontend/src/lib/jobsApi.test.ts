import { afterEach, describe, expect, it, vi } from "vitest";

import { describeJob, runJob, type JobSnapshot } from "./jobsApi";

/** Replay a fixed sequence of job snapshots: submit first, then each poll. */
function mockJobSequence(snapshots: JobSnapshot[]) {
  let i = 0;
  const fetchMock = vi.fn(async () => {
    const snap = snapshots[Math.min(i, snapshots.length - 1)];
    i += 1;
    return new Response(JSON.stringify(snap), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const base = { job_id: "abc", kind: "scan", queue_position: null } as const;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("runJob", () => {
  it("returns immediately when the job is already finished at submit", async () => {
    const fetchMock = mockJobSequence([
      { ...base, status: "done", result: { count: 7 } },
    ]);
    const out = await runJob<{ count: number }>("/jobs/scan", { bbox: [0, 0, 1, 1] });

    expect(out.ok).toBe(true);
    expect(out.result).toEqual({ count: 7 });
    // A fast job costs exactly one request; polling never starts.
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("polls until the job finishes and reports progress along the way", async () => {
    mockJobSequence([
      { ...base, status: "queued", queue_position: 2 },
      { ...base, status: "queued", queue_position: 1 },
      { ...base, status: "running", elapsed_s: 4 },
      { ...base, status: "done", result: { count: 3 } },
    ]);
    const seen: string[] = [];
    const out = await runJob("/jobs/scan", {}, { onProgress: (j) => seen.push(j.status) });

    expect(out.ok).toBe(true);
    expect(seen).toEqual(["queued", "queued", "running", "done"]);
  });

  it("surfaces the server's message when submission is refused", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "24 jobs already queued (limit 24)" }), {
            status: 429,
          })
      )
    );
    const out = await runJob("/jobs/scan", {});
    expect(out.ok).toBe(false);
    expect(out.error).toBe("24 jobs already queued (limit 24)");
  });

  it("removes abort listeners after each poll delay instead of accumulating them", async () => {
    vi.useFakeTimers();
    mockJobSequence([
      { ...base, status: "running" },
      { ...base, status: "running" },
      { ...base, status: "done", result: { count: 1 } },
    ]);
    const controller = new AbortController();
    const add = vi.spyOn(controller.signal, "addEventListener");
    const remove = vi.spyOn(controller.signal, "removeEventListener");
    const outcome = runJob("/jobs/scan", {}, { signal: controller.signal });
    await vi.runAllTimersAsync();
    expect((await outcome).ok).toBe(true);
    expect(remove.mock.calls.filter(([name]) => name === "abort")).toHaveLength(
      add.mock.calls.filter(([name]) => name === "abort").length
    );
  });

  it("stops during the delay without making another poll request", async () => {
    vi.useFakeTimers();
    const fetchMock = mockJobSequence([{ ...base, status: "running" }]);
    const controller = new AbortController();
    const outcome = runJob("/jobs/scan", {}, { signal: controller.signal });
    await vi.advanceTimersByTimeAsync(0);
    controller.abort();
    expect(await outcome).toMatchObject({ ok: false, error: "cancelled" });
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("surfaces a failure discovered during polling", async () => {
    let call = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        call += 1;
        if (call === 1) {
          return new Response(JSON.stringify({ ...base, status: "running" }), { status: 200 });
        }
        return new Response(
          JSON.stringify({ detail: "the segmentation backend is unreachable." }),
          { status: 502 }
        );
      })
    );
    const out = await runJob("/jobs/scan", {});
    expect(out.ok).toBe(false);
    expect(out.error).toBe("the segmentation backend is unreachable.");
    expect(out.jobId).toBe("abc");
  });

  it("identifies a lost ticket without resubmitting a scan", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ...base, status: "running" })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "unknown or expired job id" }), { status: 404 }));
    vi.stubGlobal("fetch", fetchMock);
    const out = await runJob("/jobs/scan", {});
    expect(out.errorCode).toBe("job_missing");
    expect(out.error).toContain("API restarted");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it.each(["submit", "poll"])("finishes immediately on an error snapshot at %s", async (stage) => {
    const fetchMock = mockJobSequence([
      ...(stage === "poll" ? [{ ...base, status: "running" as const }] : []),
      { ...base, status: "error", error: "paint failed" },
    ]);
    const out = await runJob("/jobs/paint", {});
    expect(out.ok).toBe(false);
    expect(out.error).toBe("paint failed");
    expect(fetchMock).toHaveBeenCalledTimes(stage === "poll" ? 2 : 1);
  });

  it("reports a cancelled job rather than hanging", async () => {
    mockJobSequence([
      { ...base, status: "queued" },
      { ...base, status: "cancelled" },
    ]);
    const out = await runJob("/jobs/scan", {});
    expect(out.ok).toBe(false);
    expect(out.error).toBe("scan cancelled");
  });

  it("never throws when the network drops", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    }));
    const out = await runJob("/jobs/scan", {});
    expect(out.ok).toBe(false);
    expect(out.error).toContain("review API");
  });
});

describe("describeJob", () => {
  it("says how many scans are ahead of a queued one", () => {
    expect(describeJob({ ...base, status: "queued", queue_position: 2 })).toBe(
      "Queued — 2 scans ahead of this one…"
    );
    expect(describeJob({ ...base, status: "queued", queue_position: 1 })).toBe(
      "Queued — 1 scan ahead of this one…"
    );
    expect(describeJob({ ...base, status: "queued", queue_position: 0 })).toBe(
      "Queued — starting shortly…"
    );
  });

  it("counts up while running and says nothing once finished", () => {
    expect(describeJob({ ...base, status: "running", elapsed_s: 12.4 })).toBe("Scanning… 12s");
    expect(describeJob({ ...base, status: "done" })).toBe("");
  });
});
