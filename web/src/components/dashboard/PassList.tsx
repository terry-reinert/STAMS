import type { KeyboardEvent } from "react";

import { ACTIVE_STATES } from "@/api/types";
import type { Pass, SatelliteOut, ScheduledPass, TrackStatus } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { PASS_WINDOW_HOURS, passKey, samePass } from "@/lib/passes";
import { formatDuration, formatUtcTime } from "@/lib/format";
import { cn } from "@/lib/utils";

interface PassListProps {
  passes: Pass[];
  selected: Pass | null;
  /** The running track; the row for its pass is badged. */
  track?: TrackStatus | null;
  /** The scheduler row for a pass, if any; a row is badged with its status. */
  rowFor?: (pass: Pass) => ScheduledPass | undefined;
  onSelect: (pass: Pass) => void;
  minElevation: number;
  onMinElevation: (value: number) => void;
  query: string;
  onQuery: (value: string) => void;
  satellites?: Record<number, SatelliteOut>;
  /** True while the first pass list is loading, so the empty message waits. */
  loading?: boolean;
  /** The failure of the last pass request; the empty message is not shown while it is set. */
  error?: string | null;
}

function emptyText(minElevation: number, query: string): string {
  return query.trim() === ""
    ? `No passes above ${minElevation}° in the next ${PASS_WINDOW_HOURS} hours`
    : `No passes match "${query.trim()}" above ${minElevation}°`;
}

/** The row to move from: the focused one, else the selected one; -1 when neither is listed. */
function moveSelection(event: KeyboardEvent<HTMLElement>, passes: Pass[], selected: Pass | null) {
  const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
  if (step === 0 || passes.length === 0) {
    return null;
  }
  event.preventDefault();
  const rows = [...event.currentTarget.querySelectorAll<HTMLElement>('[role="option"]')];
  const focused = rows.indexOf(document.activeElement as HTMLElement);
  const current = focused === -1 ? passes.findIndex((pass) => samePass(selected, pass)) : focused;
  const index = Math.min(Math.max(current + step, 0), passes.length - 1);
  return { pass: passes[index] as Pass, row: rows[index] };
}

function transponderText(pass: Pass, satellites: Record<number, SatelliteOut>): string {
  const found = satellites[pass.norad_id]?.transponders.find(
    (transponder) => transponder.uuid === pass.transponder_uuid,
  );
  return found?.description ?? "";
}

function ScheduleBadge({ scheduled }: { scheduled: ScheduledPass | undefined }) {
  switch (scheduled?.status) {
    case "queued":
      return (
        <Badge variant="outline" className="border-accent-edge text-accent">
          QUEUED
        </Badge>
      );
    case "forced":
      return <Badge>FORCED</Badge>;
    case "skipped":
      return (
        <Badge variant="secondary" title={scheduled.reason ?? undefined}>
          SKIPPED
        </Badge>
      );
    case "running":
      return <Badge variant="outline">RUNNING</Badge>;
    default:
      return null;
  }
}

interface RowProps {
  pass: Pass;
  scheduled: ScheduledPass | undefined;
  selected: boolean;
  tracking: boolean;
  description: string;
  onSelect: (pass: Pass) => void;
}

function PassRow({ pass, scheduled, selected, tracking, description, onSelect }: RowProps) {
  return (
    <button
      type="button"
      role="option"
      aria-selected={selected}
      onClick={() => onSelect(pass)}
      className={cn(
        "num flex w-full flex-wrap items-center gap-x-2 border-l-2 px-3 py-2 text-left text-sm",
        selected ? "border-accent-edge bg-accent-wash" : "border-transparent hover:bg-control",
        pass.stale && "opacity-50",
      )}
    >
      <span className="font-medium">{pass.name}</span>
      <span>· {formatUtcTime(pass.aos).slice(0, 5)}</span>
      <span>· {formatDuration(pass.duration_s)}</span>
      <span>· max {Math.round(pass.max_elevation_deg)}°</span>
      {description !== "" && <span className="text-muted">· {description}</span>}
      {tracking ? <Badge>TRACKING</Badge> : <ScheduleBadge scheduled={scheduled} />}
      {pass.stale && <Badge variant="outline">STALE</Badge>}
    </button>
  );
}

export function PassList(props: PassListProps) {
  const { passes, selected, onSelect, minElevation, onMinElevation, query, onQuery } = props;
  const satellites = props.satellites ?? {};
  const running = props.track != null && ACTIVE_STATES.has(props.track.state) ? props.track : null;
  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <h2 className="label">UPCOMING PASSES · {PASS_WINDOW_HOURS}H · UTC</h2>
      <div className="flex gap-2">
        <Input
          type="number"
          aria-label="Minimum elevation"
          className="w-16"
          value={minElevation}
          onChange={(event) => onMinElevation(Number(event.target.value))}
        />
        <Input
          type="search"
          aria-label="Search passes"
          placeholder="search"
          value={query}
          onChange={(event) => onQuery(event.target.value)}
        />
      </div>
      {passes.length === 0 && props.loading !== true && (props.error ?? null) === null && (
        <p className="px-3 py-2 text-sm text-muted">{emptyText(minElevation, query)}</p>
      )}
      <div
        role="listbox"
        aria-label="Upcoming passes"
        className="flex flex-col"
        onKeyDown={(event) => {
          const move = moveSelection(event, passes, selected);
          if (move !== null) {
            onSelect(move.pass);
            move.row?.focus();
          }
        }}
      >
        {passes.map((pass) => (
          <PassRow
            key={passKey(pass)}
            pass={pass}
            scheduled={props.rowFor?.(pass)}
            selected={samePass(selected, pass)}
            tracking={samePass(running, pass)}
            description={transponderText(pass, satellites)}
            onSelect={onSelect}
          />
        ))}
      </div>
    </section>
  );
}
