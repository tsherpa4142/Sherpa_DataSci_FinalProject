/** Switch the sidebar between scan, review and layer controls. */

import { useRef } from "react";
import { SIDEBAR_MODES, type SidebarMode } from "../../hooks/useSidebarMode";

export interface SidebarModeTabsProps {
  mode: SidebarMode;
  setMode: (mode: SidebarMode) => void;
  /** Count shown beside each tab; null hides the badge. */
  badges: Record<SidebarMode, number | null>;
  /** Top nav bar (SHERP) vs legacy sidebar strip. */
  variant?: "sidebar" | "bar";
}

const LABELS: Record<SidebarMode, string> = {
  scan: "Scan",
  review: "Review",
  layers: "Layers",
};

export default function SidebarModeTabs({
  mode,
  setMode,
  badges,
  variant = "sidebar",
}: SidebarModeTabsProps) {
  const stripRef = useRef<HTMLDivElement | null>(null);

  function onKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    const delta = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    let next: SidebarMode | null = null;
    if (delta !== 0) {
      const i = SIDEBAR_MODES.indexOf(mode);
      next = SIDEBAR_MODES[(i + delta + SIDEBAR_MODES.length) % SIDEBAR_MODES.length];
    } else if (e.key === "Home") {
      next = SIDEBAR_MODES[0];
    } else if (e.key === "End") {
      next = SIDEBAR_MODES[SIDEBAR_MODES.length - 1];
    }
    if (!next) return;
    e.preventDefault();
    setMode(next);
    // Follow focus, as the tabs pattern expects — otherwise the next arrow key
    // starts over from whichever tab the user originally clicked.
    stripRef.current?.querySelector<HTMLButtonElement>(`#mode-tab-${next}`)?.focus();
  }

  return (
    <div
      ref={stripRef}
      className={variant === "bar" ? "nav-bar-modes" : "mode-tabs"}
      role="tablist"
      aria-label="Sidebar mode"
      onKeyDown={onKeyDown}
    >
      {SIDEBAR_MODES.map((m) => {
        const active = m === mode;
        const badge = badges[m];
        return (
          <button
            key={m}
            id={`mode-tab-${m}`}
            type="button"
            role="tab"
            aria-selected={active}
            aria-pressed={variant === "bar" ? active : undefined}
            aria-controls={`mode-panel-${m}`}
            tabIndex={active ? 0 : -1}
            className={
              variant === "bar"
                ? `mode-tab-bar${active ? " active" : ""}`
                : `mode-tab${active ? " active" : ""}`
            }
            onClick={() => setMode(m)}
          >
            {LABELS[m]}
            {badge != null && badge > 0 && (
              <span className="mode-tab-badge">{badge > 999 ? "999+" : badge}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}
