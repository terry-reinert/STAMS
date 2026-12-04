import type { Transponder, TransponderOverride, TransponderStatus } from "@/api/types";
import { parseMhz } from "@/lib/format";

export const NO_MODE = "none";

export interface TransponderDraft {
  description: string;
  uplinkLow: string;
  uplinkHigh: string;
  downlinkLow: string;
  downlinkHigh: string;
  uplinkMode: string;
  downlinkMode: string;
  inverting: boolean;
  subtone: string;
  callsign: string;
  status: TransponderStatus;
  calDown: string;
  calUp: string;
  retuneThreshold: string;
}

const mhzText = (hz: number | null | undefined): string =>
  hz === null || hz === undefined ? "" : String(hz / 1_000_000);
const numText = (value: number | null | undefined): string =>
  value === null || value === undefined ? "" : String(value);

/** The transponder with the override's set fields laid over it; null and unset leave it alone. */
export function overlay(base: Transponder, override: TransponderOverride | undefined): Transponder {
  const set = Object.entries(override ?? {}).filter(([, value]) => value !== null);
  return { ...base, ...Object.fromEntries(set) };
}

const textOf = (value: string | null): string => value ?? "";
const modeOf = (value: string | null): string => value ?? NO_MODE;

/** Start from the override's value where it has one, else from the transponder's. */
export function draftOf(
  base: Transponder,
  override: TransponderOverride | undefined,
): TransponderDraft {
  const shown = overlay(base, override);
  return {
    description: shown.description,
    uplinkLow: mhzText(shown.uplink_low_hz),
    uplinkHigh: mhzText(shown.uplink_high_hz),
    downlinkLow: mhzText(shown.downlink_low_hz),
    downlinkHigh: mhzText(shown.downlink_high_hz),
    uplinkMode: modeOf(shown.uplink_mode),
    downlinkMode: modeOf(shown.downlink_mode),
    inverting: shown.inverting,
    subtone: numText(shown.subtone_hz),
    callsign: textOf(shown.callsign),
    status: shown.status,
    calDown: numText(override?.cal_down_hz),
    calUp: numText(override?.cal_up_hz),
    retuneThreshold: numText(override?.retune_threshold_hz),
  };
}

type Parsed<T> = { value: T } | { error: string };

function parseHz(text: string): Parsed<number | null> {
  if (text.trim() === "") {
    return { value: null };
  }
  const hz = parseMhz(text);
  return hz === null ? { error: "not a frequency in MHz" } : { value: hz };
}

function parseNumber(text: string): Parsed<number | null> {
  if (text.trim() === "") {
    return { value: null };
  }
  const value = Number(text);
  return Number.isFinite(value) ? { value } : { error: "not a number" };
}

function parseWhole(text: string): Parsed<number | null> {
  const parsed = parseNumber(text);
  if ("error" in parsed || parsed.value === null || Number.isInteger(parsed.value)) {
    return parsed;
  }
  return { error: "must be a whole number" };
}

type NumericKey = {
  [K in keyof TransponderOverride]-?: TransponderOverride[K] extends number | null | undefined
    ? K
    : never;
}[keyof TransponderOverride];

const NUMERIC_FIELDS: {
  draft: keyof TransponderDraft;
  key: NumericKey;
  parse: (text: string) => Parsed<number | null>;
}[] = [
  { draft: "uplinkLow", key: "uplink_low_hz", parse: parseHz },
  { draft: "uplinkHigh", key: "uplink_high_hz", parse: parseHz },
  { draft: "downlinkLow", key: "downlink_low_hz", parse: parseHz },
  { draft: "downlinkHigh", key: "downlink_high_hz", parse: parseHz },
  { draft: "subtone", key: "subtone_hz", parse: parseNumber },
  { draft: "calDown", key: "cal_down_hz", parse: parseWhole },
  { draft: "calUp", key: "cal_up_hz", parse: parseWhole },
  { draft: "retuneThreshold", key: "retune_threshold_hz", parse: parseWhole },
];

export type DraftErrors = Partial<Record<keyof TransponderDraft, string>>;

type Entries = [keyof TransponderOverride, unknown, unknown][];

const modeValue = (text: string): string | null => (text === NO_MODE ? null : text);

function textEntries(draft: TransponderDraft, base: Transponder): Entries {
  return [
    ["description", draft.description, base.description],
    ["uplink_mode", modeValue(draft.uplinkMode), base.uplink_mode],
    ["downlink_mode", modeValue(draft.downlinkMode), base.downlink_mode],
    ["inverting", draft.inverting, base.inverting],
    ["callsign", draft.callsign === "" ? null : draft.callsign, base.callsign],
    ["status", draft.status, base.status],
  ];
}

function numericEntries(
  draft: TransponderDraft,
  base: Transponder,
): { entries: Entries; errors: DraftErrors } {
  const entries: Entries = [];
  const errors: DraftErrors = {};
  const original = base as unknown as Record<string, unknown>;
  for (const field of NUMERIC_FIELDS) {
    const parsed = field.parse(draft[field.draft] as string);
    if ("error" in parsed) {
      errors[field.draft] = parsed.error;
    } else {
      entries.push([field.key, parsed.value, original[field.key]]);
    }
  }
  return { entries, errors };
}

function keptFields(
  base: Transponder,
  existing: TransponderOverride | undefined,
  entries: Entries,
): Record<string, unknown> {
  const prior = (existing ?? {}) as unknown as Record<string, unknown>;
  const target: Record<string, unknown> = { uuid: base.uuid };
  for (const [key, value, original] of entries) {
    const changed = value !== (original ?? null) && value !== null;
    if (prior[key] !== undefined || changed) {
      target[key] = value;
    }
  }
  return target;
}

/**
 * The override a draft describes, or the errors in it; `null` when nothing differs from the
 * transponder and no override field was already set. A field is kept when the draft differs
 * from the transponder or the existing override already set it; the calibration and retune
 * fields have no transponder value, so they are kept when filled.
 */
export function overrideOf(
  base: Transponder,
  existing: TransponderOverride | undefined,
  draft: TransponderDraft,
): { override: TransponderOverride | null } | { errors: DraftErrors } {
  const numeric = numericEntries(draft, base);
  if (Object.keys(numeric.errors).length > 0) {
    return { errors: numeric.errors };
  }
  const target = keptFields(base, existing, [...textEntries(draft, base), ...numeric.entries]);
  if (Object.keys(target).length === 1) {
    return { override: null };
  }
  return { override: target as unknown as TransponderOverride };
}
