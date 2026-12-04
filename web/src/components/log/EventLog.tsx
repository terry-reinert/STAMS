import { useEffect, useMemo, useState } from "react";

import { get } from "@/api/client";
import type { StationEvent } from "@/api/types";
import { Choice } from "@/components/station/Choice";
import { Badge } from "@/components/ui/badge";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { describeEvent } from "@/lib/events";
import { formatUtcTime } from "@/lib/format";
import { mergeEvents } from "@/lib/log";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

const ALL = "all";
const TYPES = [
  ALL,
  "track.alert",
  "track.state",
  "device.health",
  "source.status",
  "catalog.updated",
  "settings.changed",
] as const;

/** The recent server events merged with the live ones, filterable by type. */
export function EventLog() {
  const { state } = useStation();
  const [recent, setRecent] = useState<StationEvent[] | null>(null);
  const [type, setType] = useState<string>(ALL);

  useEffect(() => {
    get<StationEvent[]>("/events/recent?limit=500").then(setRecent).catch(reportError);
  }, []);

  const events = useMemo(() => {
    const merged = mergeEvents(recent ?? [], state.log);
    return type === ALL ? merged : merged.filter((event) => event.type === type);
  }, [recent, state.log, type]);

  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <h2 className="label">Event log</h2>
      <div className="w-56">
        <Choice label="Event type" value={type} options={TYPES} onChange={setType} />
      </div>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Time</TableHead>
            <TableHead>Type</TableHead>
            <TableHead>Event</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {recent !== null && events.length === 0 && (
            <TableRow>
              <TableCell colSpan={3} className="text-muted">
                {type === ALL ? "No events yet" : `No ${type} events yet`}
              </TableCell>
            </TableRow>
          )}
          {events.map((event) => (
            <TableRow key={`${event.time}${event.type}${JSON.stringify(event.data)}`}>
              <TableCell className="num text-muted">{formatUtcTime(event.time)}</TableCell>
              <TableCell>
                <Badge variant="outline">{event.type}</Badge>
              </TableCell>
              <TableCell>{describeEvent(event)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </section>
  );
}
