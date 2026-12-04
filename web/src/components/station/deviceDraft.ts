import type { ApiError } from "@/api/client";
import type { DeviceConfig, DeviceOut, Role } from "@/api/types";
import { fieldErrorsByPath } from "@/lib/schema";
import type { SchemaField } from "@/lib/schema";

export type DeviceKind = "radio" | "rotator";

export const KIND_ROLES: Record<DeviceKind, Role[]> = {
  radio: ["uplink", "downlink"],
  rotator: ["rotator"],
};

export interface Draft {
  name: string;
  kind: DeviceKind | null;
  driver: string;
  roles: Role[];
  settings: Record<string, unknown>;
  az: string;
  el: string;
}

export interface PlacedErrors {
  fields: Record<string, string>;
  settings: Record<string, string>;
  other: string[];
}

export const NO_ERRORS: PlacedErrors = { fields: {}, settings: {}, other: [] };

const TOP_FIELDS = new Set(["name", "driver", "roles", "az_offset_deg", "el_offset_deg"]);
const SETTINGS = "settings.";

export function isRotator(device: DeviceOut): boolean {
  return "az_min_deg" in device.capabilities;
}

function kindOf(device: DeviceConfig, known: DeviceOut | undefined): DeviceKind {
  if (known !== undefined) {
    return isRotator(known) ? "rotator" : "radio";
  }
  return device.roles.includes("rotator") ? "rotator" : "radio";
}

export function draftOf(device: DeviceConfig | undefined, known: DeviceOut | undefined): Draft {
  if (device === undefined) {
    return { name: "", kind: null, driver: "", roles: [], settings: {}, az: "0", el: "0" };
  }
  return {
    name: device.name,
    kind: kindOf(device, known),
    driver: device.driver,
    roles: device.roles,
    settings: device.settings,
    az: String(device.az_offset_deg),
    el: String(device.el_offset_deg),
  };
}

function degrees(text: string): number {
  return text.trim() === "" ? 0 : Number(text);
}

export function configOf(draft: Draft): DeviceConfig {
  const rotator = draft.kind === "rotator";
  return {
    name: draft.name.trim(),
    driver: draft.driver,
    settings: draft.settings,
    roles: draft.roles,
    coverage: null,
    az_offset_deg: rotator ? degrees(draft.az) : 0,
    el_offset_deg: rotator ? degrees(draft.el) : 0,
  };
}

function sortedJson(value: Record<string, unknown>): string {
  return JSON.stringify(Object.entries(value).toSorted(([a], [b]) => a.localeCompare(b)));
}

function withClearedDefaults(
  original: Record<string, unknown>,
  next: Record<string, unknown>,
  fields: SchemaField[],
): Record<string, unknown> {
  const restored = { ...next };
  for (const field of fields) {
    if (field.name in original && !(field.name in next) && field.default !== undefined) {
      restored[field.name] = field.default;
    }
  }
  return restored;
}

/** The fields of `next` that differ from `original`; settings go whole when any changed. */
export function changesOf(
  original: DeviceConfig,
  next: DeviceConfig,
  fields: SchemaField[],
): Partial<DeviceConfig> {
  const patch: Partial<DeviceConfig> = {};
  if (next.name !== original.name) {
    patch.name = next.name;
  }
  if (next.driver !== original.driver) {
    patch.driver = next.driver;
  }
  if (next.az_offset_deg !== original.az_offset_deg) {
    patch.az_offset_deg = next.az_offset_deg;
  }
  if (next.el_offset_deg !== original.el_offset_deg) {
    patch.el_offset_deg = next.el_offset_deg;
  }
  if (next.roles.join() !== original.roles.join()) {
    patch.roles = next.roles;
  }
  const settings = withClearedDefaults(original.settings, next.settings, fields);
  if (sortedJson(settings) !== sortedJson(original.settings)) {
    patch.settings = settings;
  }
  return patch;
}

function placeOne(placed: PlacedErrors, path: string, message: string, names: Set<string>): void {
  const setting = path.startsWith(SETTINGS) ? path.slice(SETTINGS.length) : null;
  if (setting !== null && names.has(setting)) {
    placed.settings[setting] ??= message;
  } else if (TOP_FIELDS.has(path)) {
    placed.fields[path] ??= message;
  } else {
    placed.other.push(`${path}: ${message}`);
  }
}

/**
 * Place a 422's messages under the dialog's fields. The request body reports paths under
 * `body`, settings validation under `devices[index]`; anything else is listed apart.
 */
export function placeErrors(err: ApiError, index: number, fields: SchemaField[]): PlacedErrors {
  const prefixes = ["body", `devices[${index}]`];
  const names = new Set(fields.map((field) => field.name));
  const placed: PlacedErrors = { fields: {}, settings: {}, other: [] };
  for (const prefix of prefixes) {
    for (const [path, message] of Object.entries(fieldErrorsByPath(err, prefix))) {
      placeOne(placed, path, message, names);
    }
  }
  for (const { field, message } of err.fields) {
    if (!prefixes.some((prefix) => field.startsWith(`${prefix}.`))) {
      placed.other.push(`${field}: ${message}`);
    }
  }
  return placed;
}
