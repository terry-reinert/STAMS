import { ApiError } from "@/api/client";
import type { Role, SatelliteConfig, TransponderOverride } from "@/api/types";

export const DEFAULT_CHOICE = "default";
export const NO_DEFAULT_TRANSPONDER = "none";

export interface EditorDraft {
  priority: string;
  minElevation: string;
  defaultTransponder: string | null;
  calDown: string;
  calUp: string;
  devices: Partial<Record<Role, string>>;
  overrides: TransponderOverride[];
}

export type EditorErrors = Record<string, string>;

export function draftOf(config: SatelliteConfig): EditorDraft {
  return {
    priority: String(config.priority),
    minElevation: String(config.min_elevation_deg),
    defaultTransponder: config.default_transponder,
    calDown: String(config.cal_down_hz),
    calUp: String(config.cal_up_hz),
    devices: config.device_overrides,
    overrides: config.transponders,
  };
}

const isWhole = (text: string): boolean => text.trim() !== "" && Number.isInteger(Number(text));
const isNumber = (text: string): boolean => text.trim() !== "" && Number.isFinite(Number(text));

/** Messages for the fields that are not numbers; the server checks the bounds. */
export function validate(draft: EditorDraft): EditorErrors {
  const errors: EditorErrors = {};
  if (!isWhole(draft.priority)) {
    errors["priority"] = "must be a whole number";
  }
  if (!isNumber(draft.minElevation)) {
    errors["min_elevation_deg"] = "must be a number";
  }
  if (!isWhole(draft.calDown)) {
    errors["cal_down_hz"] = "must be a whole number";
  }
  if (!isWhole(draft.calUp)) {
    errors["cal_up_hz"] = "must be a whole number";
  }
  return errors;
}

const sameDevices = (a: EditorDraft["devices"], b: EditorDraft["devices"]): boolean =>
  JSON.stringify(Object.entries(a).toSorted()) === JSON.stringify(Object.entries(b).toSorted());

/** The patch for a valid draft: changed fields, plus the full override list and device map. */
export function changesOf(config: SatelliteConfig, draft: EditorDraft): Record<string, unknown> {
  const changes: Record<string, unknown> = {};
  const scalars: [string, number, number][] = [
    ["priority", Number(draft.priority), config.priority],
    ["min_elevation_deg", Number(draft.minElevation), config.min_elevation_deg],
    ["cal_down_hz", Number(draft.calDown), config.cal_down_hz],
    ["cal_up_hz", Number(draft.calUp), config.cal_up_hz],
  ];
  for (const [key, value, current] of scalars) {
    if (value !== current) {
      changes[key] = value;
    }
  }
  if (draft.defaultTransponder !== config.default_transponder) {
    changes["default_transponder"] = draft.defaultTransponder;
  }
  if (!sameDevices(draft.devices, config.device_overrides)) {
    changes["device_overrides"] = draft.devices;
  }
  changes["transponders"] = draft.overrides;
  return changes;
}

const FIELD = /^satellites\[\d+\]\.(.*)$/;
const OVERRIDE_FIELD = /^transponders\[(\d+)\]\.(.*)$/;

export interface PlacedErrors {
  /** Messages by config field name, or by `transponders:<uuid>` for an override. */
  errors: EditorErrors;
  /** Messages for fields that belong to no input here. */
  unplaced: string[];
}

function placeOne(field: string, message: string, draft: EditorDraft): [string, string] | null {
  const path = FIELD.exec(field)?.[1];
  if (path === undefined) {
    return null;
  }
  const inOverride = OVERRIDE_FIELD.exec(path);
  if (inOverride === null) {
    return [path, message];
  }
  const uuid = draft.overrides[Number(inOverride[1])]?.uuid;
  return uuid === undefined ? null : [`transponders:${uuid}`, `${inOverride[2]}: ${message}`];
}

/** Sort a 422's fields into those with an input in the editor and the rest. */
export function placeErrors(err: ApiError, draft: EditorDraft): PlacedErrors {
  const errors: EditorErrors = {};
  const unplaced: string[] = [];
  for (const { field, message } of err.fields) {
    const placed = placeOne(field, message, draft);
    if (placed === null) {
      unplaced.push(`${field}: ${message}`);
    } else {
      errors[placed[0]] ??= placed[1];
    }
  }
  return { errors, unplaced };
}

/** The config a successful save of `draft` leaves behind, for when the reply carries none. */
export function configOf(config: SatelliteConfig, draft: EditorDraft): SatelliteConfig {
  return {
    ...config,
    priority: Number(draft.priority),
    min_elevation_deg: Number(draft.minElevation),
    default_transponder: draft.defaultTransponder,
    cal_down_hz: Number(draft.calDown),
    cal_up_hz: Number(draft.calUp),
    device_overrides: draft.devices,
    transponders: draft.overrides,
  };
}
