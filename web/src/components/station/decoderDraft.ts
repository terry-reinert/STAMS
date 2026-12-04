import type { ApiError } from "@/api/client";
import type { DecoderConfig } from "@/api/types";
import { fieldErrorsByPath } from "@/lib/schema";
import type { SchemaField } from "@/lib/schema";

export interface Draft {
  name: string;
  driver: string;
  settings: Record<string, unknown>;
}

export interface PlacedErrors {
  fields: Record<string, string>;
  settings: Record<string, string>;
  other: string[];
}

export const NO_ERRORS: PlacedErrors = { fields: {}, settings: {}, other: [] };

const TOP_FIELDS = new Set(["name", "driver"]);
const SETTINGS = "settings.";

export function draftOf(decoder: DecoderConfig | undefined): Draft {
  return decoder === undefined
    ? { name: "", driver: "", settings: {} }
    : { name: decoder.name, driver: decoder.driver, settings: decoder.settings };
}

/** The list that results from saving `draft`: appended when adding, else replacing `original`. */
export function withDraft(
  decoders: DecoderConfig[],
  original: DecoderConfig | undefined,
  draft: Draft,
): DecoderConfig[] {
  const name = draft.name.trim();
  if (original === undefined) {
    return [...decoders, { name, driver: draft.driver, enabled: true, settings: draft.settings }];
  }
  return decoders.map((entry) =>
    entry.name === original.name
      ? { ...entry, name, driver: draft.driver, settings: draft.settings }
      : entry,
  );
}

/** The message to show under the name when another decoder already has it, else undefined. */
export function duplicateName(
  decoders: DecoderConfig[],
  original: DecoderConfig | undefined,
  name: string,
): string | undefined {
  const taken = decoders.some(
    (entry) => entry.name === name.trim() && entry.name !== original?.name,
  );
  return taken ? `A decoder named ${name.trim()} already exists` : undefined;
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
 * Place a 422's messages under the dialog's fields. Paths arrive as `decoders[index].name`,
 * `.driver`, or `.settings.<key>`; anything else is listed apart.
 */
export function placeErrors(err: ApiError, index: number, fields: SchemaField[]): PlacedErrors {
  const prefix = `decoders[${index}]`;
  const names = new Set(fields.map((field) => field.name));
  const placed: PlacedErrors = { fields: {}, settings: {}, other: [] };
  for (const [path, message] of Object.entries(fieldErrorsByPath(err, prefix))) {
    placeOne(placed, path, message, names);
  }
  for (const { field, message } of err.fields) {
    if (!field.startsWith(`${prefix}.`)) {
      placed.other.push(`${field}: ${message}`);
    }
  }
  return placed;
}
