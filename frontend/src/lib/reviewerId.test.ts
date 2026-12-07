import { afterEach, describe, expect, it } from "vitest";
import { getReviewerId, setReviewerId } from "./reviewerId";
import { HOUSEHOLDS_SCHEMA, PULL_ENDPOINTS } from "./exportSchemas";

describe("reviewerId", () => {
  afterEach(() => {
    setReviewerId("human");
  });

  it("defaults to human and persists a custom name", () => {
    expect(getReviewerId()).toBe("human");
    setReviewerId("alex");
    expect(getReviewerId()).toBe("alex");
  });
});

describe("exportSchemas households", () => {
  it("documents frame_key and detection_id", () => {
    const fields = HOUSEHOLDS_SCHEMA.map((r) => r.field);
    expect(fields).toContain("frame_key");
    expect(fields).toContain("detection_id");
  });

  it("lists frame drift and detection-events pull endpoints", () => {
    const paths = PULL_ENDPOINTS.map((e) => e.path);
    expect(paths).toContain("/api/frame/drift");
    expect(paths).toContain("/api/detection-events");
  });
});
