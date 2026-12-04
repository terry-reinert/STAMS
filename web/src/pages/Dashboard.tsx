import { useState } from "react";

import { ACTIVE_STATES } from "@/api/types";
import type { Pass, TrackStatus } from "@/api/types";
import { PassList } from "@/components/dashboard/PassList";
import { PassPanel } from "@/components/dashboard/PassPanel";
import { StationPanel } from "@/components/dashboard/StationPanel";
import { usePasses } from "@/hooks/usePasses";
import { useSatellites } from "@/hooks/useSatellites";
import { filterPasses, samePass } from "@/lib/passes";
import { useStation } from "@/store";

const MIN_ELEVATION_KEY = "stams.minElevation";
const DEFAULT_MIN_ELEVATION = 10;

function readMinElevation(): number {
  try {
    const stored = localStorage.getItem(MIN_ELEVATION_KEY);
    const value = Number(stored);
    if (stored !== null && stored.trim() !== "" && Number.isFinite(value)) {
      return value;
    }
  } catch {
    // Storage is blocked; the default applies.
  }
  return DEFAULT_MIN_ELEVATION;
}

function saveMinElevation(value: number): void {
  try {
    localStorage.setItem(MIN_ELEVATION_KEY, String(value));
  } catch {
    // The value still applies for this session.
  }
}

function LivePanel({ track }: { track: TrackStatus }) {
  return (
    <section className="border border-border bg-panel p-4">
      <h2 className="text-base font-medium">{track.name}</h2>
      <p className="label">{track.state}</p>
    </section>
  );
}

export function Dashboard() {
  const { state } = useStation();
  const [minElevation, setMinElevation] = useState(readMinElevation);
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<Pass | null>(null);
  const { passes, error } = usePasses({ hours: 24, minElevation });
  const satellites = useSatellites();

  const shown = filterPasses(passes, { query, minElevation, now: new Date() });
  const selected = shown.find((pass) => samePass(picked, pass)) ?? shown[0] ?? null;
  const tracking = state.track !== null && ACTIVE_STATES.has(state.track.state);

  const changeMinElevation = (value: number) => {
    setMinElevation(value);
    saveMinElevation(value);
  };

  return (
    <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)_minmax(0,1fr)] gap-4 p-4">
      <div className="flex flex-col gap-2">
        <PassList
          passes={shown}
          selected={selected}
          onSelect={setPicked}
          minElevation={minElevation}
          onMinElevation={changeMinElevation}
          query={query}
          onQuery={setQuery}
          satellites={satellites}
        />
        {error !== null && <p className="text-sm text-fault">{error}</p>}
      </div>
      {tracking && state.track !== null ? (
        <LivePanel track={state.track} />
      ) : (
        selected !== null && (
          <PassPanel
            key={`${selected.norad_id}|${selected.aos}`}
            pass={selected}
            satellite={satellites[selected.norad_id]}
          />
        )
      )}
      <StationPanel />
    </div>
  );
}
