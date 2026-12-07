/** Track which group of map controls is open. */
import { useCallback, useEffect, useRef, useState } from "react";

export const SIDEBAR_MODES = ["scan", "review", "layers"] as const;
export type SidebarMode = (typeof SIDEBAR_MODES)[number];

export interface UseSidebarModeResult {
  mode: SidebarMode;
  /** Set by a tab click; also cancels the pending auto-switch for this queue. */
  setMode: (mode: SidebarMode) => void;
}

export function useSidebarMode(queueLength: number): UseSidebarModeResult {
  const [mode, setModeState] = useState<SidebarMode>("scan");
  const hadQueue = useRef(queueLength > 0);

  useEffect(() => {
    const has = queueLength > 0;
    if (has && !hadQueue.current) setModeState("review");
    hadQueue.current = has;
  }, [queueLength]);

  const setMode = useCallback((next: SidebarMode) => setModeState(next), []);

  return { mode, setMode };
}
