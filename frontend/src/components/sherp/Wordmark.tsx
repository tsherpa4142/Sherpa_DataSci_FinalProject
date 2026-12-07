import { Link } from "react-router-dom";

export function Wordmark({ to = "/" }: { to?: string }) {
  return (
    <Link className="wordmark" to={to} aria-label="Back to map workspace">
      <span className="mark" aria-hidden="true">
        <i />
        <i />
        <i />
      </span>
      SHERP
    </Link>
  );
}