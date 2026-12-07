import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import GridReviewPanel from "./GridReviewPanel";
import GridReviewActionsPanel from "./GridReviewActionsPanel";

it("offers approval on purple cells and reports them separately from green", () => {
  const approve = vi.fn();
  render(<GridReviewPanel loading={false} loadError={null} actionError={null} activeId="r32c21" busy={false}
    summary={{ complete: 6, ai_reviewed: 2, pending: 4, total: 10, done: false, active_id: "r32c21" }}
    sectionStatus={() => "ai_reviewed"} onOpenActions={vi.fn()}
    onFocusCell={vi.fn()} onUndoComplete={vi.fn()} onNextUnreviewed={vi.fn()} onNextFlagged={vi.fn()} />);
  expect(screen.getByText(/4 green · 2 purple · 4 pending · 0 yellow · 0 blue/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Approve → green" })).not.toBeInTheDocument();
  render(<GridReviewActionsPanel activeId="r32c21" status="ai_reviewed" communityStatus={null} busy={false}
    loading={false} loadError={null} actionError={null} onMarkComplete={approve} onMarkAiReviewed={vi.fn()}
    onFlagCommunity={vi.fn()} onMarkCommunityReviewed={vi.fn()} onClearCommunity={vi.fn()} />);
  expect(screen.getByRole("button", { name: "Mark automated review → purple" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Remove mark" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Approve → green" }));
  expect(approve).toHaveBeenCalledOnce();
});

it("does not report human review finished while purple cells still await approval", () => {
  render(<GridReviewPanel loading={false} loadError={null} actionError={null} activeId={null} busy={false}
    summary={{ complete: 6, ai_reviewed: 2, pending: 0, total: 6, done: true, active_id: null }}
    sectionStatus={() => null} onOpenActions={vi.fn()} onFocusCell={vi.fn()}
    onUndoComplete={vi.fn()} onNextUnreviewed={vi.fn()} onNextFlagged={vi.fn()} />);
  expect(screen.getByText(/2 cells await human approval/)).toBeInTheDocument();
  expect(screen.queryByText(/All scanned cells reviewed/)).not.toBeInTheDocument();
});

it("flags a cell for community review and jumps to the next flagged cell", () => {
  const reviewed = vi.fn();
  const nextFlagged = vi.fn();
  render(<GridReviewPanel loading={false} loadError={null} actionError={null} activeId="r32c21" busy={false}
    summary={{ complete: 6, ai_reviewed: 2, pending: 4, total: 10, done: false, active_id: "r32c21", community_flagged: 2, community_reviewed: 1 }}
    sectionStatus={() => "pending"} onOpenActions={vi.fn()}
    onFocusCell={vi.fn()} onUndoComplete={vi.fn()} onNextUnreviewed={vi.fn()} onNextFlagged={nextFlagged} />);
  expect(screen.getByText(/2 yellow · 1 blue/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Next flagged" }));
  expect(nextFlagged).toHaveBeenCalledOnce();

  render(<GridReviewActionsPanel activeId="r32c21" status="pending" communityStatus="flagged" busy={false}
    loading={false} loadError={null} actionError={null} onMarkComplete={vi.fn()} onMarkAiReviewed={vi.fn()}
    onFlagCommunity={vi.fn()} onMarkCommunityReviewed={reviewed} onClearCommunity={vi.fn()} />);
  expect(screen.getByText("Marked for community review")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Mark for community review" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Clear community mark" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Mark community reviewed → light blue" }));
  expect(reviewed).toHaveBeenCalledOnce();
});
