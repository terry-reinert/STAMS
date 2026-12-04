import { useEffect, useMemo, useState } from "react";

import { get } from "@/api/client";
import { ACTIVE_STATES } from "@/api/types";
import type { TelemetryRecord, TrackState } from "@/api/types";
import { FRAME_LIMIT } from "@/lib/events";
import { useFrames, useStation, useTrack } from "@/store";

const IDLE_FETCH_LIMIT = 50;

interface TelemetryResult {
  /** Newest first. */
  frames: TelemetryRecord[];
  loading: boolean;
  error: string | null;
}

/** How many times a track has ended, counted as entries into `done` or `aborted`. */
function useTrackEnds(trackState: TrackState | undefined): number {
  const [seen, setSeen] = useState(trackState);
  const [ends, setEnds] = useState(0);
  if (trackState !== seen) {
    setSeen(trackState);
    if (trackState === "done" || trackState === "aborted") {
      setEnds(ends + 1);
    }
  }
  return ends;
}

/**
 * The frames to show: the tracked pass's while a track is active, else the latest of any pass.
 *
 * Fetched once per pass, and once per track end, then kept current by live frame events.
 */
export function useTelemetry(): TelemetryResult {
  const { state } = useStation();
  const liveFrames = useFrames();
  const track = useTrack();
  const active = track !== null && ACTIVE_STATES.has(track.state);
  const passId = active ? track.pass_id : null;
  const trackEnds = useTrackEnds(track?.state);

  // Nothing is fetched before the first snapshot says whether a track is active. Each new pass,
  // track end, and socket reconnect gets its own fetch; the idle key holds across idle states.
  const key =
    track === null
      ? null
      : `${active ? `pass:${passId}` : "idle"}:${trackEnds}:${state.reconnects}`;

  const [fetched, setFetched] = useState<TelemetryRecord[]>([]);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (key === null) {
      return;
    }
    let current = true;
    const query =
      passId === null
        ? `/telemetry?limit=${IDLE_FETCH_LIMIT}`
        : `/telemetry?limit=${FRAME_LIMIT}&pass_id=${passId}`;
    get<TelemetryRecord[]>(query)
      .then((found) => {
        if (current) {
          setFetched(found);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (current) {
          setFetched([]);
          setError(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (current) {
          setLoadedKey(key);
        }
      });
    return () => {
      current = false;
    };
    // The key stands for the pass and the track end, which are what trigger a fetch.
  }, [key]);

  const frames = useMemo(() => {
    const wanted = (frame: TelemetryRecord) => passId === null || frame.pass_id === passId;
    const byId = new Map<number, TelemetryRecord>();
    for (const frame of [...fetched, ...liveFrames]) {
      if (wanted(frame)) {
        byId.set(frame.id, frame);
      }
    }
    return [...byId.values()].toSorted((a, b) => b.id - a.id).slice(0, FRAME_LIMIT);
  }, [fetched, liveFrames, passId]);

  return { frames, loading: loadedKey !== key, error };
}
