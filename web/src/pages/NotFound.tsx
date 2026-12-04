import { Link } from "react-router";

import { PAGES } from "@/components/Header";

export function NotFound() {
  return (
    <div className="flex flex-col gap-3 p-4">
      <h2 className="label">PAGE NOT FOUND</h2>
      <p className="text-sm text-muted">There is no page at this address.</p>
      <ul className="flex gap-4">
        {PAGES.map(({ to, label }) => (
          <li key={to}>
            <Link to={to} className="text-accent underline">
              {label}
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}
