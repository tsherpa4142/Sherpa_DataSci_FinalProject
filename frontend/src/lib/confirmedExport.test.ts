import { afterEach, describe, expect, it, vi } from "vitest";
import { downloadExportUrl, filenameFromContentDisposition } from "./confirmedExport";

describe("filenameFromContentDisposition", () => {
  it("reads a quoted filename", () => {
    expect(
      filenameFromContentDisposition('attachment; filename="confirmed_20250101.gpkg"')
    ).toBe("confirmed_20250101.gpkg");
  });

  it("prefers and decodes the UTF-8 form", () => {
    expect(
      filenameFromContentDisposition(
        "attachment; filename=\"fallback.csv\"; filename*=UTF-8''Ann Arbor%20households.csv"
      )
    ).toBe("Ann Arbor households.csv");
  });

  it("returns null when the server did not name the file", () => {
    expect(filenameFromContentDisposition(null)).toBeNull();
    expect(filenameFromContentDisposition("attachment")).toBeNull();
  });
});

describe("downloadExportUrl", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("saves the blob under the name the server chose, with API headers attached", async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response("gpkg-bytes", {
          status: 200,
          headers: {
            "Content-Type": "application/geopackage+sqlite3",
            "Content-Disposition": 'attachment; filename="confirmed_buildings_20260820.gpkg"',
          },
        })
    );
    vi.stubGlobal("fetch", fetchMock);
    const createObjectURL = vi.fn(() => "blob:mock");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL, revokeObjectURL }));
    const clicked: { href: string; download: string }[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function click(
      this: HTMLAnchorElement
    ) {
      clicked.push({ href: this.href, download: this.download });
    });

    const res = await downloadExportUrl("/api/detections/export/confirmed.gpkg", "fallback.gpkg");

    expect(res).toEqual({ ok: true, filename: "confirmed_buildings_20260820.gpkg" });
    expect(clicked).toEqual([
      { href: "blob:mock", download: "confirmed_buildings_20260820.gpkg" },
    ]);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:mock");
    // The headers a plain <a download> could never send.
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    const headers = new Headers(init.headers);
    expect(headers.get("X-CV-Area")).toBeTruthy();
    expect(headers.get("X-Reviewer")).toBeTruthy();
  });

  it("surfaces the API's message instead of saving an error body as the export", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ detail: "no confirmed buildings yet" }), {
          status: 409,
          headers: { "Content-Type": "application/json" },
        })
      )
    );

    const res = await downloadExportUrl("/api/detections/export/confirmed.gpkg", "x.gpkg");

    expect(res.ok).toBe(false);
    expect(res).toMatchObject({ error: "no confirmed buildings yet" });
  });

  it("explains a missing API key rather than downloading the 401", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 401 })));

    const res = await downloadExportUrl("/api/households.csv", "households.csv");

    expect(res.ok).toBe(false);
    expect(res.ok === false && res.error).toMatch(/API key required/);
  });
});
