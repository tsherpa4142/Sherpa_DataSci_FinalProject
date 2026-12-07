import { expect, it } from "vitest";
import { gridCellPaint } from "./gridCellStyle";

it("turns a flagged cell yellow and a community-reviewed cell light blue", () => {
  const flagged = gridCellPaint("ai_reviewed", "flagged", false);
  const reviewed = gridCellPaint("complete", "reviewed", false);
  expect(flagged.fillColor).toBe("#fbbf24");
  expect(flagged.color).toBe("#f59e0b");
  expect(flagged.fill).toBe(true);
  expect(flagged.dashArray).toBe("8 6");
  expect(reviewed.fillColor).toBe("#7dd3fc");
  expect(reviewed.color).toBe("#38bdf8");
  expect(reviewed.dashArray).toBe("");
});

it("clears the fill when the Select tool is inspecting the cell", () => {
  const flagged = gridCellPaint("complete", "flagged", true, true);
  const reviewed = gridCellPaint("complete", "reviewed", true, true);
  const approved = gridCellPaint("complete", null, true, true);
  expect(flagged.fill).toBe(false);
  expect(flagged.fillOpacity).toBe(0);
  expect(flagged.color).toBe("#f59e0b");
  expect(reviewed.fill).toBe(false);
  expect(reviewed.color).toBe("#38bdf8");
  expect(approved.fill).toBe(false);
  expect(approved.color).toBe("#86efac");
});

it("keeps green for done and purple for automated review that is still waiting", () => {
  expect(gridCellPaint("complete", null, false).fillColor).toBe("#bbf7d0");
  expect(gridCellPaint("ai_reviewed", null, false).fillColor).toBe("#a855f7");
  expect(gridCellPaint("pending", null, false).fillColor).toBe("#fbbf24");
});
