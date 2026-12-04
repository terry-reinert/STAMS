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
  drivers: DriverSchemas;
  sources: SourceSchemas;
}

/** Load the driver and source settings schemas once per mount; null until both arrive. */
export function useSchemas(): Schemas | null {
  const [schemas, setSchemas] = useState<Schemas | null>(null);

  useEffect(() => {
    let current = true;
    Promise.all([get<DriverSchemas>("/schema/drivers"), get<SourceSchemas>("/schema/sources")])
      .then(([drivers, sources]) => {
        if (current) {
          setSchemas({ drivers, sources });
        }
      })
      .catch(reportError);
    return () => {
      current = false;
    };
  }, []);

  return schemas;
}
