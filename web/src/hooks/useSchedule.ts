import { useEffect, useMemo, useState } from "react";

import { get } from "@/api/client";
import type { ScheduledPass } from "@/api/types";
import { samePass, type PassLike } from "@/lib/passes";
import { useStation } from "@/store";

interface ScheduleResult {
  rows: ScheduledPass[];
  /** The row for a pass, matched by satellite and an AOS within the server's tolerance. */
  rowFor: (pass: PassLike) => ScheduledPass | undefined;
  /** The earliest pass the scheduler will track: the first queued or forced row. */
  next: ScheduledPass | null;
  loading: boolean;
  error: string | null;
}

/** The scheduler's pass list, refetched when the schedule, catalog, or settings change. */
export function useSchedule(): ScheduleResult {
  const { state } = useStation();
  const [rows, setRows] = useState<ScheduledPass[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // The version counters are triggers, not inputs.
  useEffect(() => {
    let current = true;
    get<ScheduledPass[]>("/schedule")
      .then((fetched) => {
        if (current) {
          setRows(fetched);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (current) {
          setError(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (current) {
          setLoading(false);
        }
      });
    return () => {
      current = false;
    };
  }, [state.scheduleVersion, state.catalogVersion, state.settingsVersion]);

  return useMemo(
    () => ({
      rows,
      rowFor: (pass: PassLike) => rows.find((row) => samePass(row, pass)),
      next: rows.find((row) => row.status === "queued" || row.status === "forced") ?? null,
      loading,
      error,
    }),
    [rows, loading, error],
  );
}
