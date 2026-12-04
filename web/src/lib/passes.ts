import type { Pass } from "@/api/types";

/** How far ahead the dashboard predicts passes. */
export const PASS_WINDOW_HOURS = 24;

interface PassFilter {
  query: string;
  minElevation: number;
  now: Date;
}

export function filterPasses(passes: Pass[], { query, minElevation, now }: PassFilter): Pass[] {
  const needle = query.trim().toLowerCase();
  return passes.filter(
    (pass) =>
      new Date(pass.los).getTime() > now.getTime() &&
      pass.max_elevation_deg >= minElevation &&
      (needle === "" ||
        pass.name.toLowerCase().includes(needle) ||
        String(pass.norad_id).includes(needle)),
  );
}

/** Anything that names one pass of one satellite: a predicted pass, a schedule row, a track. */
export interface PassLike {
  norad_id: number | null;
  aos: string | null;
}

/** How far apart two predictions of one pass may put its AOS, as the server allows. */
export const SAME_PASS_TOLERANCE_MS = 1000;

/**
 * Whether two pass-like objects are the same pass: the same satellite, with AOS instants
 * within {@link SAME_PASS_TOLERANCE_MS}. Predictions made at different times differ slightly.
 */
export function samePass(a: PassLike | null, b: PassLike | null): boolean {
  if (a === null || b === null || a.norad_id === null || a.norad_id !== b.norad_id) {
    return false;
  }
  if (a.aos === null || b.aos === null) {
    return false;
  }
  return Math.abs(Date.parse(a.aos) - Date.parse(b.aos)) <= SAME_PASS_TOLERANCE_MS;
}

/** A React list key for a pass; use {@link samePass} to compare passes. */
export function passKey(pass: PassLike): string {
  return `${pass.norad_id}|${pass.aos}`;
}
