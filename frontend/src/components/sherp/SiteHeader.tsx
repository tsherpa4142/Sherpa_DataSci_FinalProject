import { Link } from "react-router-dom";
import { Wordmark } from "./Wordmark";

export function SiteHeader({ mapPath }: { mapPath: string }) {
  return (
    <header className="site-header">
      <div className="wrap header-inner">
        <Wordmark to={mapPath} />
        <nav aria-label="Project">
          <Link to={mapPath}>Map editor</Link>
        </nav>
      </div>
    </header>
  );
}