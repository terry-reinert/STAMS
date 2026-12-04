import { useEffect, useState } from "react";

import { get } from "@/api/client";
import type { JsonSchema } from "@/lib/schema";
import { reportError } from "@/lib/toast";

export interface DriverSchemas {
  radios: Record<string, JsonSchema>;
  rotators: Record<string, JsonSchema>;
}

export interface SourceSchemas {
  element_sources: Record<string, JsonSchema>;
  transponder_sources: Record<string, JsonSchema>;
}

export interface Schemas {
  drivers?: DriverSchemas;
  sources?: SourceSchemas;
}

/** Load the driver and source settings schemas once per mount; each is absent until it arrives. */
export function useSchemas(): Schemas {
  const [schemas, setSchemas] = useState<Schemas>({});

  useEffect(() => {
    let current = true;
    get<DriverSchemas>("/schema/drivers")
      .then((drivers) => current && setSchemas((previous) => ({ ...previous, drivers })))
      .catch(reportError);
    get<SourceSchemas>("/schema/sources")
      .then((sources) => current && setSchemas((previous) => ({ ...previous, sources })))
      .catch(reportError);
    return () => {
      current = false;
    };
  }, []);

  return schemas;
}
