import { useEffect, useState } from "react";

import { ACTIVE_STATES } from "@/api/types";
import type { Pass, SatelliteOut, ScheduledPass, TrackStatus } from "@/api/types";
import { LivePanel } from "@/components/dashboard/LivePanel";
import { PassList } from "@/components/dashboard/PassList";
import { PassPanel } from "@/components/dashboard/PassPanel";
import { StationPanel } from "@/components/dashboard/StationPanel";
import { TelemetryFeed } from "@/components/dashboard/TelemetryFeed";
import { usePassPath } from "@/hooks/usePassPath";
import { usePasses } from "@/hooks/usePasses";
import { useSatellites } from "@/hooks/useSatellites";
import { useSchedule } from "@/hooks/useSchedule";
import { filterPasses, PASS_WINDOW_HOURS, samePass } from "@/lib/passes";
import { useTrack } from "@/store";

const MIN_ELEVATION_KEY = "stams.minElevation";
const DEFAULT_MIN_ELEVATION = 10;

function clampElevation(value: number): number {
  return Math.min(Math.max(Number.isFinite(value) ? value : 0, 0), 90);
}

function readMinElevation(): number {
  try {
    const stored = localStorage.getItem(MIN_ELEVATION_KEY);
    const value = Number(stored);
    if (stored !== null && stored.trim() !== "" && Number.isFinite(value)) {
      return clampElevation(value);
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

function LiveTrack({
  track,
  satellites,
  onDismiss,
}: {
  track: TrackStatus;
  satellites: Record<number, SatelliteOut>;
  onDismiss: () => void;
}) {
  const path = usePassPath(track.norad_id, track.aos);
  const satellite = track.norad_id === null ? undefined : satellites[track.norad_id];
  return <LivePanel track={track} satellite={satellite} path={path} onDismiss={onDismiss} />;
}

function CenterPanel({
  track,
  selected,
  scheduled,
  peeking,
  satellites,
}: {
  track: TrackStatus | null;
  peeking: boolean;
  selected: Pass | null;
  scheduled: ScheduledPass | undefined;
  satellites: Record<number, SatelliteOut>;
}) {
  const [dismissed, setDismissed] = useState<{ passId: number | null } | undefined>();
  if (track !== null && !peeking && showsLive(track, dismissed)) {
    return (
      <LiveTrack
        track={track}
        satellites={satellites}
        onDismiss={() => setDismissed({ passId: track.pass_id })}
      />
    );
  }
  if (selected === null) {
    return null;
  }
  return (
    <PassPanel
      key={`${selected.norad_id}|${selected.aos}`}
      pass={selected}
      satellite={satellites[selected.norad_id]}
      scheduled={scheduled}
    />
  );
}

function showsLive(track: TrackStatus, dismissed: { passId: number | null } | undefined): boolean {
  if (ACTIVE_STATES.has(track.state)) {
    return true;
  }
  const ended = track.state === "done" || track.state === "aborted";
  return ended && (dismissed === undefined || dismissed.passId !== track.pass_id);
}

interface Peek {
  pass: Pass;
  passId: number | null;
}

/**
 * The pass the operator clicked while a track was active, shown in the center in place of the
 * live panel. It ends when the track ends or another one starts, and the tracked row ends it.
 */
function usePeek(track: TrackStatus | null) {
  const [peek, setPeek] = useState<Peek | null>(null);
  const active = track !== null && ACTIVE_STATES.has(track.state);
  const stale = peek !== null && (!active || peek.passId !== track.pass_id);
  useEffect(() => {
    if (stale) {
      setPeek(null);
    }
  }, [stale]);
  const tracked = active ? track : null;
  const choose = (pass: Pass) => {
    setPeek(
      tracked !== null && !samePass(pass, tracked) ? { pass, passId: tracked.pass_id } : null,
    );
  };
  const peeking = peek !== null && !stale && !samePass(peek.pass, tracked);
  return { peeking, choose };
}

export function Dashboard() {
  const track = useTrack();
  const [minElevation, setMinElevation] = useState(readMinElevation);
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<Pass | null>(null);
  const { passes, error, loading } = usePasses({ hours: PASS_WINDOW_HOURS, minElevation });
  const satellites = useSatellites();
  const { rowFor } = useSchedule();
  const { peeking: peekedAt, choose } = usePeek(track);

  const shown = filterPasses(passes, { query, minElevation, now: new Date() });
  const selected = shown.find((pass) => samePass(picked, pass)) ?? shown[0] ?? null;

  const pickedGone = picked !== null && !shown.some((pass) => samePass(picked, pass));
  useEffect(() => {
    if (pickedGone) {
      setPicked(null);
    }
  }, [pickedGone]);

  const peeking = peekedAt && selected !== null && samePass(picked, selected);
  const select = (pass: Pass) => {
    setPicked(pass);
    choose(pass);
  };

  const changeMinElevation = (value: number) => {
    const clamped = clampElevation(value);
    setMinElevation(clamped);
    saveMinElevation(clamped);
  };

  return (
    <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)_minmax(0,1fr)] gap-4 p-4">
      <div className="flex flex-col gap-2">
        <PassList
          passes={shown}
          selected={selected}
          track={track}
          rowFor={rowFor}
          onSelect={select}
          minElevation={minElevation}
          onMinElevation={changeMinElevation}
          query={query}
          onQuery={setQuery}
          satellites={satellites}
          loading={loading}
          error={error}
        />
        {error !== null && <p className="text-sm text-fault">{error}</p>}
      </div>
      <CenterPanel
        track={track}
        selected={selected}
        peeking={peeking}
        scheduled={selected === null ? undefined : rowFor(selected)}
        satellites={satellites}
      />
      <StationPanel />
      <div className="col-span-3">
        <TelemetryFeed />
      </div>
    </div>
  );
}
