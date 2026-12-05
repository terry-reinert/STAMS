import { useEffect, useState } from "react";

import { get } from "@/api/client";
import type { TelemetryRecord } from "@/api/types";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatHexPreview, formatUtcTime } from "@/lib/format";

const FRAME_LIMIT = 500;

/** The stored frames of one pass, newest first, fetched once when shown; `total` is the pass's frame count. */
export function FrameList({ passId, total }: { passId: number; total: number }) {
  const [frames, setFrames] = useState<TelemetryRecord[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    get<TelemetryRecord[]>(`/telemetry?pass_id=${passId}&limit=${FRAME_LIMIT}`)
      .then((found) => current && setFrames(found))
      .catch(
        (err: unknown) => current && setError(err instanceof Error ? err.message : String(err)),
      );
    return () => {
      current = false;
    };
  }, [passId]);

  if (error !== null) {
    return <p className="text-sm text-fault">{error}</p>;
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Time (UTC)</TableHead>
          <TableHead>Decoder</TableHead>
          <TableHead>Bytes</TableHead>
          <TableHead>Hex</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {frames?.length === 0 && (
          <TableRow>
            <TableCell colSpan={4} className="text-muted">
              No frames stored
            </TableCell>
          </TableRow>
        )}
        {total > FRAME_LIMIT && (
          <TableRow>
            <TableCell colSpan={4} className="text-muted">
              newest {FRAME_LIMIT} of {total}
            </TableCell>
          </TableRow>
        )}
        {frames?.map((frame) => (
          <TableRow key={frame.id}>
            <TableCell className="num">{formatUtcTime(frame.received_at)}</TableCell>
            <TableCell>{frame.source}</TableCell>
            <TableCell className="num">{frame.length}</TableCell>
            <TableCell className="num text-muted" title={frame.raw_hex}>
              {formatHexPreview(frame.raw_hex)}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
