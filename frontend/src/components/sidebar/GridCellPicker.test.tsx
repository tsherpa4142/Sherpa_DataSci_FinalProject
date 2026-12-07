import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import GridCellPicker from "./GridCellPicker";

it("normalizes cell IDs and explains unknown cells", () => {
  const focus = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true);
  render(<GridCellPicker busy={false} onFocus={focus} />);
  fireEvent.change(screen.getByRole("textbox", { name: "Review cell ID" }), { target: { value: " R32C21 " } });
  fireEvent.click(screen.getByRole("button", { name: "Go to cell" }));
  expect(focus).toHaveBeenCalledWith("r32c21");
  expect(screen.getByRole("status")).toHaveTextContent("Cell not found");
  fireEvent.click(screen.getByRole("button", { name: "Go to cell" }));
  expect(screen.queryByRole("status")).toBeNull();
});

it("prevents navigation while a mark is saving", () => {
  render(<GridCellPicker busy={true} onFocus={vi.fn()} />);
  expect(screen.getByRole("textbox", { name: "Review cell ID" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Go to cell" })).toBeDisabled();
});
