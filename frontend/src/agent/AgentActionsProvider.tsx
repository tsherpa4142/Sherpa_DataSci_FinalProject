/** Makes the map actions available to the chat panel through React context. */
import { createContext, useContext, type ReactNode } from "react";
import type { AgentActions } from "./types";

const AgentActionsContext = createContext<AgentActions | null>(null);

export function AgentActionsProvider({
  actions,
  children,
}: {
  actions: AgentActions;
  children: ReactNode;
}) {
  return (
    <AgentActionsContext.Provider value={actions}>{children}</AgentActionsContext.Provider>
  );
}

export function useAgentActionsContext(): AgentActions {
  const ctx = useContext(AgentActionsContext);
  if (!ctx) {
    throw new Error("useAgentActionsContext must be used within AgentActionsProvider");
  }
  return ctx;
}
