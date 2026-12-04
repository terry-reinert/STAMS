import { useCallback, useEffect, useState } from "react";

import { get } from "@/api/client";
import type { SatelliteOut } from "@/api/types";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

export interface Catalog {
  satellites: SatelliteOut[];
  query: string;
  setQuery: (query: string) => void;
  enabledOnly: boolean;
  setEnabledOnly: (enabledOnly: boolean) => void;
  reload: () => void;
}

/** The satellite list for a server-side search, reloaded on demand and on catalog updates. */
export function useCatalog(): Catalog {
  const { state } = useStation();
  const [satellites, setSatellites] = useState<SatelliteOut[]>([]);
  const [query, setQuery] = useState("");
  const [enabledOnly, setEnabledOnly] = useState(false);
  const [reloads, setReloads] = useState(0);
  const reload = useCallback(() => setReloads((count) => count + 1), []);

  useEffect(() => {
    let current = true;
    const params = new URLSearchParams({ query, enabled_only: String(enabledOnly) });
    get<SatelliteOut[]>(`/satellites?${params}`)
      .then((found) => {
        if (current) {
          setSatellites(found);
        }
      })
      .catch(reportError);
    return () => {
      current = false;
    };
  }, [query, enabledOnly, reloads, state.catalogVersion]);

  return { satellites, query, setQuery, enabledOnly, setEnabledOnly, reload };
}
