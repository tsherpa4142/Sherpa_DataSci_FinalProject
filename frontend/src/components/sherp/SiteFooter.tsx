import { Wordmark } from "./Wordmark";

export function SiteFooter({ mapPath }: { mapPath: string }) {
  return (
    <footer className="site-footer">
      <div className="wrap footer-inner">
        <div>
          <Wordmark to={mapPath} />
          <p>DATASCI 507 · University of Michigan</p>
        </div>
      </div>
    </footer>
  );
}