import { useCallback, useEffect, useState } from "react";

import { get } from "@/api/client";
import type { Pass } from "@/api/types";
import { filterPasses } from "@/lib/passes";
import { useStation, useTrack } from "@/store";

interface PassesOptions {
  hours: number;
  minElevation: number;
}

interface PassesResult {
  passes: Pass[];
  loading: boolean;
  error: string | null;
  reload: () => void;
}

function earliestLos(passes: Pass[]): number | null {
  const times = passes.map((pass) => new Date(pass.los).getTime());
  return times.length === 0 ? null : Math.min(...times);
}

export function usePasses({ hours, minElevation }: PassesOptions): PassesResult {
  const { state } = useStation();
  const [fetched, setFetched] = useState<Pass[]>([]);
  const [now, setNow] = useState(() => new Date());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloads, setReloads] = useState(0);
  const reload = useCallback(() => setReloads((count) => count + 1), []);
  const trackState = useTrack()?.state;
  const finished = trackState === "done" || trackState === "aborted" ? trackState : null;

  // `reloads`, the version counters, and `finished` are triggers, not inputs.
  useEffect(() => {
    let current = true;
    setLoading(true);
    get<Pass[]>(`/passes?hours=${hours}&min_elevation=${minElevation}`)
      .then((passes) => {
        if (current) {
          setFetched(passes);
          setNow(new Date());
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
          setLoading(false);
        }
      });
    return () => {
      current = false;
    };
  }, [hours, minElevation, reloads, state.catalogVersion, state.settingsVersion, finished]);

  const passes = filterPasses(fetched, { query: "", minElevation: 0, now });
  const los = earliestLos(passes);
  useEffect(() => {
    if (los === null) {
      return;
    }
    const timer = setTimeout(
      () => {
        setNow(new Date());
        reload();
      },
      Math.max(los - Date.now(), 0) + 1,
    );
    return () => clearTimeout(timer);
  }, [los, reload]);

  return { passes, loading, error, reload };
}
