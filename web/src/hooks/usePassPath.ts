import { useEffect, useState } from "react";

import { get } from "@/api/client";
import type { Look } from "@/api/types";
import { reportError } from "@/lib/toast";

interface Loaded {
  key: string;
  path: Look[];
}

export function usePassPath(noradId: number | null, aos: string | null): Look[] {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const key = noradId === null || aos === null ? null : `${noradId}|${aos}`;

  useEffect(() => {
    if (noradId === null || aos === null || key === null) {
      return;
    }
    let current = true;
    get<Look[]>(`/passes/${noradId}/path?aos=${encodeURIComponent(aos)}`)
      .then((path) => {
        if (current) {
          setLoaded({ key, path });
        }
      })
      .catch(reportError);
    return () => {
      current = false;
    };
  }, [noradId, aos, key]);

  return loaded !== null && loaded.key === key ? loaded.path : [];
}
