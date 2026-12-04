import { useEffect, useState } from "react";
import { useNavigate } from "react-router";

import { del, post } from "@/api/client";
import { ACTIVE_STATES } from "@/api/types";
import {
  Command,
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import { reportError } from "@/lib/toast";
import { useStation, useTrack } from "@/store";

const PAGES = [
  { to: "/", label: "Dashboard" },
  { to: "/station", label: "Station" },
  { to: "/satellites", label: "Satellites" },
  { to: "/log", label: "Log" },
];

export function CommandPalette() {
  const [open, setOpen] = useState(false);
  const navigate = useNavigate();
  const { state } = useStation();
  const track = useTrack();
  const tracking = track !== null && ACTIVE_STATES.has(track.state);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setOpen((value) => !value);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, []);

  const run = (action: () => unknown): void => {
    setOpen(false);
    Promise.resolve().then(action).catch(reportError);
  };

  const refreshSources = (): Promise<unknown> =>
    Promise.all(Object.keys(state.sources).map((name) => post(`/sources/${name}/refresh`)));

  return (
    <CommandDialog open={open} onOpenChange={setOpen}>
      <Command>
        <CommandInput placeholder="Type a command" />
        <CommandList>
          <CommandEmpty>No commands match.</CommandEmpty>
          <CommandGroup>
            {PAGES.map(({ to, label }) => (
              <CommandItem key={to} onSelect={() => run(() => navigate(to))}>
                {label}
              </CommandItem>
            ))}
            {tracking && (
              <CommandItem onSelect={() => run(() => del("/track"))}>Stop tracking</CommandItem>
            )}
            <CommandItem onSelect={() => run(refreshSources)}>Refresh all sources</CommandItem>
          </CommandGroup>
        </CommandList>
      </Command>
    </CommandDialog>
  );
}
