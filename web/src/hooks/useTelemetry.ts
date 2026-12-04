import { useEffect, useMemo, useRef, useState } from "react";

import { get } from "@/api/client";
import { ACTIVE_STATES } from "@/api/types";
import type { TelemetryRecord } from "@/api/types";
import { FRAME_LIMIT } from "@/lib/events";
import { useStation, useTrack } from "@/store";

const IDLE_FETCH_LIMIT = 50;

interface TelemetryResult {
  /** Newest first. */
  frames: TelemetryRecord[];
  loading: boolean;
  error: string | null;
}

/**
 * The frames to show: the tracked pass's while a track is active, else the latest of any pass.
 *
 * Fetched once per pass, and once per track end, then kept current by live frame events.
 */
export function useTelemetry(): TelemetryResult {
  const { state } = useStation();
  const track = useTrack();
  const active = track !== null && ACTIVE_STATES.has(track.state);
  const passId = active ? track.pass_id : null;
  const ended = track !== null && (track.state === "done" || track.state === "aborted");

  // Nothing is fetched before the first snapshot says whether a track is active. Once a track ends the key holds through idle, so only the next track or end refetches.
  const idleKey = useRef("latest");
  if (ended) {
    idleKey.current = `end:${track.pass_id}`;
  }
  const key = track === null ? null : active ? `pass:${passId}` : idleKey.current;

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
    for (const frame of [...fetched, ...state.frames]) {
      if (wanted(frame)) {
        byId.set(frame.id, frame);
      }
    }
    return [...byId.values()].toSorted((a, b) => b.id - a.id).slice(0, FRAME_LIMIT);
  }, [fetched, state.frames, passId]);

  return { frames, loading: loadedKey !== key, error };
}
