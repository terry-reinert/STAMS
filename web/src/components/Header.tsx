import { useEffect, useState } from "react";
import { NavLink } from "react-router";

import type { DeviceState } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { formatUtcTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import { useStation } from "@/store";

const DOT_CLASS: Record<DeviceState, string> = {
  connected: "bg-accent",
  connecting: "bg-muted animate-pulse",
  disconnected: "bg-muted",
  faulted: "bg-fault",
};

export const PAGES = [
  { to: "/", label: "Dashboard" },
  { to: "/station", label: "Station" },
  { to: "/satellites", label: "Satellites" },
  { to: "/log", label: "Log" },
];

function utcNow(): string {
  return `${formatUtcTime(new Date().toISOString())} UTC`;
}

function Clock() {
  const [now, setNow] = useState(utcNow);
  useEffect(() => {
    const timer = setInterval(() => setNow(utcNow()), 1000);
    return () => clearInterval(timer);
  }, []);
  return <span className="num text-muted">{now}</span>;
}

export function Header() {
  const { state, settled, settings } = useStation();
  return (
    <header className="flex items-center gap-4 border-b border-border bg-panel px-4 py-2">
      <h1 className="label text-accent">STAMS</h1>
      <span className="text-muted">
        {settled ? (settings?.location?.name ?? "location unset") : "…"}
      </span>
      <Clock />
      <div className="flex items-center gap-1.5">
        {Object.values(state.devices).map(({ config, health }) => (
          <span
            key={config.name}
            title={`${config.name}: ${health.state}`}
            data-state={health.state}
            className={cn("size-2.5 rounded-full", DOT_CLASS[health.state])}
          />
        ))}
      </div>
      {settled && !state.connected && <Badge variant="destructive">LINK LOST</Badge>}
      <nav className="ml-auto flex gap-3">
        {PAGES.map(({ to, label }) => (
          <NavLink
            key={to}
            to={to}
            end={to === "/"}
            className={({ isActive }) => cn("label", isActive ? "text-accent" : "text-muted")}
          >
            {label}
          </NavLink>
        ))}
      </nav>
    </header>
  );
}
