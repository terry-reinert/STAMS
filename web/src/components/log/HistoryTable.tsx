import { useEffect, useState } from "react";

import { get } from "@/api/client";
import type { PassRecord } from "@/api/types";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDeg, formatUtcDate, formatUtcTime } from "@/lib/format";
import { reportError } from "@/lib/toast";
import { useTrack } from "@/store";

const UUID_CHARS = 8;

function devicesText(devices: Record<string, string>): string {
  return Object.entries(devices)
    .map(([role, name]) => `${role}: ${name}`)
    .join(", ");
}

function outcomeClass(outcome: string | null): string {
  if (outcome === "completed") {
    return "text-accent";
  }
  if (outcome === "skipped") {
    return "text-muted-foreground italic";
  }
  return outcome === "aborted" ? "text-fault" : "text-muted";
}

function PassRow({ pass }: { pass: PassRecord }) {
  return (
    <TableRow>
      <TableCell className="num">
        {formatUtcDate(pass.aos)} {formatUtcTime(pass.aos)}
      </TableCell>
      <TableCell>{pass.name}</TableCell>
      <TableCell className="num text-muted" title={pass.transponder_uuid ?? undefined}>
        {pass.transponder_uuid?.slice(0, UUID_CHARS)}
      </TableCell>
      <TableCell>{devicesText(pass.devices)}</TableCell>
      <TableCell className="num">{formatDeg(pass.max_elevation_deg)}</TableCell>
      <TableCell className={outcomeClass(pass.outcome)}>{pass.outcome ?? "running"}</TableCell>
      <TableCell className="text-muted">{pass.outcome_reason}</TableCell>
      <TableCell className="num">{pass.command_count}</TableCell>
      <TableCell className="num">{pass.retune_count}</TableCell>
    </TableRow>
  );
}

/** The last hundred tracked passes, reloaded when a track finishes. */
export function HistoryTable() {
  const [passes, setPasses] = useState<PassRecord[] | null>(null);
  const trackState = useTrack()?.state;
  const finished = trackState === "done" || trackState === "aborted";

  useEffect(() => {
    get<PassRecord[]>("/history?limit=100").then(setPasses).catch(reportError);
  }, [finished]);

  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <h2 className="label">Pass history</h2>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>AOS (UTC)</TableHead>
            <TableHead>Satellite</TableHead>
            <TableHead>Transponder</TableHead>
            <TableHead>Devices</TableHead>
            <TableHead>Max el</TableHead>
            <TableHead>Outcome</TableHead>
            <TableHead>Reason</TableHead>
            <TableHead>Commands</TableHead>
            <TableHead>Retunes</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {passes?.length === 0 && (
            <TableRow>
              <TableCell colSpan={9} className="text-muted">
                No passes recorded
              </TableCell>
            </TableRow>
          )}
          {passes?.map((pass) => (
            <PassRow key={pass.id} pass={pass} />
          ))}
        </TableBody>
      </Table>
    </section>
  );
}
