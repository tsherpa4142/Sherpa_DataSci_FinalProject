import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import EditFootprintsPanel from "./EditFootprintsPanel";

function setup(ids: number[] = [], merging = false) {
  const onDelete = vi.fn();
  const onMerge = vi.fn();
  const onClear = vi.fn();
  render(<EditFootprintsPanel mergeIds={ids} canMerge={ids.length >= 2}
    status={ids.length ? "confirmed" : null} merging={merging}
    onDelete={onDelete} onMerge={onMerge} onClear={onClear} />);
  return { onDelete, onMerge, onClear };
}

describe("EditFootprintsPanel", () => {
  it("explains how to start and disables edits without a selection", () => {
    setup();
    expect(screen.getByText("Click a building on the map to start editing.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Select 2+ to merge" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Delete" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Clear selection" })).toBeDisabled();
  });

  it("requires confirmation before deleting the selection", async () => {
    const user = userEvent.setup();
    const { onDelete } = setup([7858]);
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(screen.getByRole("alertdialog")).toBeVisible();
    expect(onDelete).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onDelete).not.toHaveBeenCalled();
  });

  it("merges the selected buildings", async () => {
    const user = userEvent.setup();
    const { onMerge } = setup([1, 2]);
    await user.click(screen.getByRole("button", { name: "Merge 2 into one" }));
    expect(onMerge).toHaveBeenCalledOnce();
  });

  it("disables actions while a mutation is running", () => {
    setup([1, 2], true);
    expect(screen.getByRole("button", { name: "Working…" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Delete" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Clear selection" })).toBeDisabled();
  });
});
