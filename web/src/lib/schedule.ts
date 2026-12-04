import type { ScheduledPass } from "@/api/types";

/**
 * The pass the scheduler will track next, by the server's rule: the first queued or forced
 * row whose AOS is after `now`. The rows come sorted by AOS.
 */
export function nextPass(rows: ScheduledPass[], now: number): ScheduledPass | null {
  return (
    rows.find(
      (row) => (row.status === "queued" || row.status === "forced") && Date.parse(row.aos) > now,
    ) ?? null
  );
}
