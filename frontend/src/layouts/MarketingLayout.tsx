import type { ReactNode } from "react";
import { SiteFooter } from "../components/sherp/SiteFooter";
import { SiteHeader } from "../components/sherp/SiteHeader";

export default function MarketingLayout({
  mapPath,
  children,
}: {
  mapPath: string;
  children: ReactNode;
}) {
  return (
    <div className="marketing-page">
      <a className="skip-link" href="#marketing-main">
        Skip to content
      </a>
      <SiteHeader mapPath={mapPath} />
      <main id="marketing-main" className="marketing-main" tabIndex={-1}>
        {children}
      </main>
      <SiteFooter mapPath={mapPath} />
    </div>
  );
}