import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import ConfirmDialog from "./ConfirmDialog";

function setup(overrides: Partial<React.ComponentProps<typeof ConfirmDialog>> = {}) {
  const onConfirm = vi.fn();
  const onCancel = vi.fn();
  render(
    <ConfirmDialog
      open
      title="Reject every remaining building?"
      body="This applies to all 42 undecided buildings."
      confirmLabel="Reject all"
      destructive
      onConfirm={onConfirm}
      onCancel={onCancel}
      {...overrides}
    />
  );
  return { onConfirm, onCancel };
}

describe("ConfirmDialog", () => {
  it("renders nothing when closed", () => {
    setup({ open: false });
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("focuses Cancel first so a stray Enter cannot confirm", () => {
    setup();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
  });

  it("keeps Tab inside the dialog", async () => {
    const user = userEvent.setup();
    setup();
    const cancel = screen.getByRole("button", { name: "Cancel" });
    const confirm = screen.getByRole("button", { name: "Reject all" });

    await user.tab();
    expect(confirm).toHaveFocus();
    // Wrapping is the point: without it, this lands on the map behind the dialog.
    await user.tab();
    expect(cancel).toHaveFocus();
    await user.tab({ shift: true });
    expect(confirm).toHaveFocus();
  });

  it("cancels on Escape", async () => {
    const user = userEvent.setup();
    const { onCancel, onConfirm } = setup();
    await user.keyboard("{Escape}");
    expect(onCancel).toHaveBeenCalledOnce();
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("confirms only when the confirm button is pressed", async () => {
    const user = userEvent.setup();
    const { onConfirm } = setup();
    await user.click(screen.getByRole("button", { name: "Reject all" }));
    expect(onConfirm).toHaveBeenCalledOnce();
  });

  it("describes the consequence to assistive tech", () => {
    setup();
    expect(screen.getByRole("alertdialog")).toHaveAccessibleDescription(
      "This applies to all 42 undecided buildings."
    );
  });
});
