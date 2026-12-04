import { useEffect, useState } from "react";

import { patch } from "@/api/client";
import type { SatelliteOut } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatAge } from "@/lib/format";
import { reportError } from "@/lib/toast";
import { transponderSummary } from "@/lib/transponders";

const DEBOUNCE_MS = 250;

interface FilterBarProps {
  query: string;
  enabledOnly: boolean;
  onQueryChange: (query: string) => void;
  onEnabledOnlyChange: (enabledOnly: boolean) => void;
}

function FilterBar({ query, enabledOnly, onQueryChange, onEnabledOnlyChange }: FilterBarProps) {
  const [text, setText] = useState(query);
  useEffect(() => {
    if (text === query) {
      return;
    }
    const timer = setTimeout(() => onQueryChange(text), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text, query, onQueryChange]);
  return (
    <div className="flex items-center gap-4">
      <Input
        type="search"
        aria-label="Search satellites"
        placeholder="Search by name or NORAD id"
        className="max-w-sm"
        value={text}
        onChange={(event) => setText(event.target.value)}
      />
      <span className="flex items-center gap-2 text-sm">
        <Switch id="enabled-only" checked={enabledOnly} onCheckedChange={onEnabledOnlyChange} />
        <Label htmlFor="enabled-only">Enabled only</Label>
      </span>
    </div>
  );
}

interface CatalogTableProps extends FilterBarProps {
  satellites: SatelliteOut[];
  onEdit: (satellite: SatelliteOut) => void;
  /** Called after a satellite is enabled or disabled, so the list can reload. */
  onChanged: () => void;
}

/** The satellite list with a debounced server search, an enable checkbox, and an edit button. */
export function CatalogTable({ satellites, onEdit, onChanged, ...filter }: CatalogTableProps) {
  const [pending, setPending] = useState(false);
  const setEnabled = (satellite: SatelliteOut, enabled: boolean) => {
    setPending(true);
    patch(`/satellites/${satellite.norad_id}`, { enabled })
      .then(onChanged)
      .catch(reportError)
      .finally(() => setPending(false));
  };
  const now = new Date();
  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <h2 className="label">Satellites</h2>
      <FilterBar {...filter} />
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Enabled</TableHead>
            <TableHead>Name</TableHead>
            <TableHead>NORAD</TableHead>
            <TableHead>Transponders</TableHead>
            <TableHead>Elements</TableHead>
            <TableHead />
          </TableRow>
        </TableHeader>
        <TableBody>
          {satellites.map((satellite) => (
            <TableRow key={satellite.norad_id}>
              <TableCell>
                <Checkbox
                  aria-label={`Enable ${satellite.name}`}
                  checked={satellite.enabled}
                  disabled={pending}
                  onCheckedChange={(checked) => setEnabled(satellite, checked)}
                />
              </TableCell>
              <TableCell className="font-medium">{satellite.name}</TableCell>
              <TableCell className="num">{satellite.norad_id}</TableCell>
              <TableCell className="text-muted">
                {transponderSummary(satellite.transponders)}
              </TableCell>
              <TableCell className="text-muted">{formatAge(satellite.epoch, now)}</TableCell>
              <TableCell>
                <Button size="sm" variant="outline" onClick={() => onEdit(satellite)}>
                  Edit
                </Button>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </section>
  );
}
