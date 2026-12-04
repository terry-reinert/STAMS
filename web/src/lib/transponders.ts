import type { SatelliteConfig, Transponder } from "@/api/types";
import { formatMhz } from "@/lib/format";

const SUMMARY_LIMIT = 3;

/** Descriptions joined with commas, the first three then `+N` for the rest, `none` when empty. */
export function transponderSummary(transponders: Transponder[]): string {
  if (transponders.length === 0) {
    return "none";
  }
  const shown = transponders.slice(0, SUMMARY_LIMIT).map((entry) => entry.description);
  const extra = transponders.length - SUMMARY_LIMIT;
  return extra > 0 ? `${shown.join(", ")} +${extra}` : shown.join(", ");
}

export function isOverridden(config: SatelliteConfig, uuid: string): boolean {
  return config.transponders.some((entry) => entry.uuid === uuid);
}

/** One frequency for equal or single edges, `low–high` otherwise, a dash for no edges. */
export function rangeText(low: number | null, high: number | null): string {
  if (low === null && high === null) {
    return "—";
  }
  if (low === null || high === null || low === high) {
    return formatMhz((low ?? high) as number);
  }
  return `${formatMhz(low)}–${formatMhz(high)}`;
}
