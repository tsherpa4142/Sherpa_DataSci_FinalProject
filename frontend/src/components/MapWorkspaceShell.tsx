import type { ReactNode } from "react";
import type { SidebarMode } from "../hooks/useSidebarMode";
import { Wordmark } from "./sherp/Wordmark";
import SidebarModeTabs from "./sidebar/SidebarModeTabs";

export interface MapWorkspaceShellProps {
  areaSlug: string;
  areaLabel: string;
  panelOpen: boolean;
  onTogglePanel: () => void;
  sidebarMode: SidebarMode;
  setSidebarMode: (mode: SidebarMode) => void;
  modeBadges: Record<SidebarMode, number | null>;
  onOpenDatabase: () => void;
  onOpenArcGis: () => void;
  onOpenDocs: () => void;
  agentOpen: boolean;
  footprintEditorOpen: boolean;
  panel: ReactNode;
  map: ReactNode;
  footprintEditor: ReactNode | null;
  agent: ReactNode;
}

export default function MapWorkspaceShell({
  areaSlug,
  areaLabel,
  panelOpen,
  onTogglePanel,
  sidebarMode,
  setSidebarMode,
  modeBadges,
  onOpenDatabase,
  onOpenArcGis,
  onOpenDocs,
  agentOpen,
  footprintEditorOpen,
  panel,
  map,
  footprintEditor,
  agent,
}: MapWorkspaceShellProps) {
  const shellClass = [
    "sherp-workspace",
    panelOpen ? "" : "sidebar-collapsed",
    agentOpen ? "" : "agent-collapsed",
    footprintEditorOpen ? "footprint-editor-open" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <section className={shellClass}>
      <header className="nav-bar">
        <div className="nav-bar-brand">
          <Wordmark to={`/${areaSlug}`} />
          <p className="nav-bar-subtitle">{areaLabel}</p>
        </div>
        <SidebarModeTabs
          variant="bar"
          mode={sidebarMode}
          setMode={setSidebarMode}
          badges={modeBadges}
        />
        <nav className="nav-bar-resources" aria-label="Project resources">
          <button type="button" onClick={onOpenDatabase}>
            Database
          </button>
          <button type="button" onClick={onOpenArcGis}>
            ArcGIS
          </button>
          <button type="button" onClick={onOpenDocs}>
            Docs
          </button>
          <button type="button" onClick={onTogglePanel} aria-expanded={panelOpen}>
            {panelOpen ? "Hide panel" : "Show panel"}
          </button>
        </nav>
      </header>
      <div className="sherp-workspace-body">
        <aside className="sidebar tools-sidebar" aria-hidden={!panelOpen} aria-label="Tools">
          {panel}
        </aside>
        {map}
        {footprintEditor}
        {agent}
      </div>
    </section>
  );
}