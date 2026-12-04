import { useEffect, useState } from "react";

import { get } from "@/api/client";
import type { SatelliteOut } from "@/api/types";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

export function useSatellites(): Record<number, SatelliteOut> {
  const { state } = useStation();
  const [satellites, setSatellites] = useState<Record<number, SatelliteOut>>({});

  useEffect(() => {
    let current = true;
    get<SatelliteOut[]>("/satellites?enabled_only=true")
      .then((found) => {
        if (current) {
          setSatellites(Object.fromEntries(found.map((sat) => [sat.norad_id, sat])));
        }
      })
      .catch(reportError);
    return () => {
      current = false;
    };
  }, [state.catalogVersion, state.settingsVersion]);

  return satellites;
}
