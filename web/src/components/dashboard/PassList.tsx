import { ACTIVE_STATES } from "@/api/types";
import type { Pass, SatelliteOut, TrackStatus } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { samePass } from "@/lib/passes";
import { formatDuration, formatUtcTime } from "@/lib/format";
import { cn } from "@/lib/utils";

interface PassListProps {
  passes: Pass[];
  selected: Pass | null;
  /** The running track; the row for its pass is badged. */
  track?: TrackStatus | null;
  onSelect: (pass: Pass) => void;
  minElevation: number;
  onMinElevation: (value: number) => void;
  query: string;
  onQuery: (value: string) => void;
  satellites?: Record<number, SatelliteOut>;
}

function transponderText(pass: Pass, satellites: Record<number, SatelliteOut>): string {
  const found = satellites[pass.norad_id]?.transponders.find(
    (transponder) => transponder.uuid === pass.transponder_uuid,
  );
  return found?.description ?? "";
}

interface RowProps {
  pass: Pass;
  selected: boolean;
  tracking: boolean;
  description: string;
  onSelect: (pass: Pass) => void;
}

function PassRow({ pass, selected, tracking, description, onSelect }: RowProps) {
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
      {tracking && <Badge>TRACKING</Badge>}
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
      <h2 className="label">UPCOMING PASSES · 24H</h2>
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
      <div role="listbox" aria-label="Upcoming passes" className="flex flex-col">
        {passes.map((pass) => (
          <PassRow
            key={`${pass.norad_id}|${pass.aos}`}
            pass={pass}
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
