import type { SatelliteConfig, Transponder } from "@/api/types";
import type { EditorErrors } from "@/components/satellites/editorDraft";
import { overlay } from "@/components/satellites/transponderDraft";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { isOverridden, rangeText } from "@/lib/transponders";

interface TransponderListProps {
  transponders: Transponder[];
  /** The config with the draft's override list, so the badge follows unsaved edits. */
  config: SatelliteConfig;
  errors: EditorErrors;
  onEdit: (transponder: Transponder) => void;
}

/** The satellite's transponders as the draft would leave them, each with an Edit button. */
export function TransponderList({ transponders, config, errors, onEdit }: TransponderListProps) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Description</TableHead>
          <TableHead>Kind</TableHead>
          <TableHead>Downlink</TableHead>
          <TableHead>Uplink</TableHead>
          <TableHead>Inverting</TableHead>
          <TableHead>Status</TableHead>
          <TableHead />
        </TableRow>
      </TableHeader>
      <TableBody>
        {transponders.map((base) => {
          const override = config.transponders.find((entry) => entry.uuid === base.uuid);
          const shown = overlay(base, override);
          const error = errors[`transponders:${base.uuid}`];
          return (
            <TableRow key={base.uuid}>
              <TableCell>
                <span className="flex items-center gap-2">
                  {shown.description}
                  {isOverridden(config, base.uuid) && <Badge variant="outline">override</Badge>}
                </span>
                {error !== undefined && <p className="text-xs text-fault">{error}</p>}
              </TableCell>
              <TableCell className="text-muted">{shown.kind}</TableCell>
              <TableCell className="num">
                {`DN ${rangeText(shown.downlink_low_hz, shown.downlink_high_hz)} · ${shown.downlink_mode ?? "—"}`}
              </TableCell>
              <TableCell className="num">
                {`UP ${rangeText(shown.uplink_low_hz, shown.uplink_high_hz)} · ${shown.uplink_mode ?? "—"}`}
              </TableCell>
              <TableCell>{shown.inverting ? "yes" : "no"}</TableCell>
              <TableCell>{shown.status}</TableCell>
              <TableCell>
                <Button size="sm" variant="outline" onClick={() => onEdit(base)}>
                  Edit
                </Button>
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}
