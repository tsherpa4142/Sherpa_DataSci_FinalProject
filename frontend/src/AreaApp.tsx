/**
 * Area router (TypeScript). Resolves /ann_arbor/* and lazy-loads the map workspace (App.tsx).
 */
import { lazy, Suspense } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { AREAS, DEFAULT_AREA } from "./areas";
import { setApiArea } from "./lib/apiClient";

const App = lazy(() => import("./App"));

export default function AreaApp() {
  const { pathname } = useLocation();
  const area = AREAS[DEFAULT_AREA];
  const base = "/" + area.slug;
  if (pathname !== base && !pathname.startsWith(base + "/")) {
    const suffix = ["/docs", "/database", "/arcgis"].includes(pathname) ? pathname : "";
    return <Navigate to={base + suffix} replace />;
  }
  document.title = area.label;
  setApiArea(area.slug);
  return (
    <Suspense fallback={<p className="docs-loading">Loading workspace…</p>}>
      <App area={area} />
    </Suspense>
  );
}
