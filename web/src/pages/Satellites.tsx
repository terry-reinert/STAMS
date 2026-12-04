import { useState } from "react";

import type { SatelliteOut } from "@/api/types";
import { CatalogTable } from "@/components/satellites/CatalogTable";
import { SatelliteEditor } from "@/components/satellites/SatelliteEditor";
import { useCatalog } from "@/hooks/useCatalog";

export function Satellites() {
  const catalog = useCatalog();
  const [chosen, setChosen] = useState<SatelliteOut | null>(null);
  const current =
    chosen === null
      ? null
      : (catalog.satellites.find((entry) => entry.norad_id === chosen.norad_id) ?? chosen);
  return (
    <div className="flex flex-col gap-4">
      <CatalogTable
        satellites={catalog.satellites}
        query={catalog.query}
        enabledOnly={catalog.enabledOnly}
        onQueryChange={catalog.setQuery}
        onEnabledOnlyChange={catalog.setEnabledOnly}
        onEdit={setChosen}
        onChanged={catalog.reload}
      />
      {current !== null && (
        <SatelliteEditor key={current.norad_id} satellite={current} onSaved={catalog.reload} />
      )}
    </div>
  );
}
