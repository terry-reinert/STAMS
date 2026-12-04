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

export function samePass(
  a: { norad_id: number | null; aos: string | null } | null,
  b: Pass,
): boolean {
  return a !== null && a.norad_id === b.norad_id && a.aos === b.aos;
}

/** The key that matches a scheduled pass to its predicted pass. */
export function passKey(pass: { norad_id: number | null; aos: string | null }): string {
  return `${pass.norad_id}|${pass.aos}`;
}
