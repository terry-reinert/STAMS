import { ACTIVE_STATES } from "@/api/types";
import type { TelemetryRecord } from "@/api/types";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useSatellites } from "@/hooks/useSatellites";
import { useTelemetry } from "@/hooks/useTelemetry";
import { formatUtcTime } from "@/lib/format";
import { useTrack } from "@/store";

const PREVIEW_BYTES = 32;

/** The first bytes of a frame in pairs, with an ellipsis when the frame is longer. */
function hexPreview(hex: string): string {
  const pairs = hex.slice(0, PREVIEW_BYTES * 2).match(/.{1,2}/g) ?? [];
  return pairs.join(" ") + (hex.length > PREVIEW_BYTES * 2 ? " …" : "");
}

function FrameRow({ frame, satellite }: { frame: TelemetryRecord; satellite: string }) {
  return (
    <TableRow>
      <TableCell className="num">{formatUtcTime(frame.received_at)}</TableCell>
      <TableCell>{satellite}</TableCell>
      <TableCell>{frame.source}</TableCell>
      <TableCell className="num">{frame.length}</TableCell>
      <TableCell className="num text-muted" title={frame.raw_hex}>
        {hexPreview(frame.raw_hex)}
      </TableCell>
    </TableRow>
  );
}

export function TelemetryFeed() {
  const { frames, error } = useTelemetry();
  const satellites = useSatellites();
  const track = useTrack();
  const tracking = track !== null && ACTIVE_STATES.has(track.state);
  const subtitle = tracking ? `live · ${track.name ?? track.norad_id ?? ""}` : "latest frames";

  const satelliteName = (frame: TelemetryRecord): string => {
    if (frame.norad_id === null) {
      return "";
    }
    return satellites[frame.norad_id]?.name ?? String(frame.norad_id);
  };

  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <div className="flex items-baseline gap-2">
        <h2 className="label">Telemetry</h2>
        <span className="text-sm text-muted">{subtitle}</span>
      </div>
      {error !== null && <p className="text-sm text-fault">{error}</p>}
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Time (UTC)</TableHead>
            <TableHead>Satellite</TableHead>
            <TableHead>Decoder</TableHead>
            <TableHead>Bytes</TableHead>
            <TableHead>Hex</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {frames.length === 0 && (
            <TableRow>
              <TableCell colSpan={5} className="text-muted">
                No frames yet
              </TableCell>
            </TableRow>
          )}
          {frames.map((frame) => (
            <FrameRow key={frame.id} frame={frame} satellite={satelliteName(frame)} />
          ))}
        </TableBody>
      </Table>
    </section>
  );
}
