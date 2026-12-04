import type { ApiError } from "@/api/client";

export interface JsonSchema {
  type?: string;
  title?: string;
  description?: string;
  enum?: unknown[];
  default?: unknown;
  properties?: Record<string, JsonSchema>;
  required?: string[];
  $defs?: Record<string, JsonSchema>;
  $ref?: string;
  anyOf?: JsonSchema[];
}

export type FieldKind = "string" | "integer" | "number" | "boolean" | "enum" | "json";

export interface SchemaField {
  name: string;
  title: string;
  description?: string;
  kind: FieldKind;
  options?: string[];
  required: boolean;
  default?: unknown;
}

const SCALAR_KINDS: ReadonlySet<string> = new Set(["string", "integer", "number", "boolean"]);

function resolveRef(root: JsonSchema, node: JsonSchema): JsonSchema {
  if (node.$ref === undefined) {
    return node;
  }
  const target = root.$defs?.[node.$ref.split("/").at(-1) ?? ""];
  if (target === undefined) {
    throw new Error(`schema reference ${node.$ref} has no definition in $defs`);
  }
  return { ...target, ...node };
}

function unwrapNullable(node: JsonSchema): { inner: JsonSchema; nullable: boolean } {
  if (node.anyOf === undefined) {
    return { inner: node, nullable: false };
  }
  const variants = node.anyOf.filter((variant) => variant.type !== "null");
  const nullable = variants.length < node.anyOf.length;
  const only = variants.length === 1 ? variants[0] : undefined;
  return { inner: only ?? {}, nullable };
}

function kindOf(node: JsonSchema): FieldKind {
  if (node.enum !== undefined) {
    return "enum";
  }
  if (node.type !== undefined && SCALAR_KINDS.has(node.type)) {
    return node.type as FieldKind;
  }
  return "json";
}

function titleFrom(name: string): string {
  return name
    .split("_")
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}

function fieldOf(root: JsonSchema, name: string, property: JsonSchema): SchemaField {
  const { inner, nullable } = unwrapNullable(property);
  const resolved = resolveRef(root, inner);
  const field: SchemaField = {
    name,
    title: property.title ?? titleFrom(name),
    kind: kindOf(resolved),
    required: !nullable && (root.required ?? []).includes(name),
  };
  const description = property.description ?? resolveRef(root, property).description;
  if (description !== undefined) {
    field.description = description;
  }
  if (resolved.enum !== undefined) {
    field.options = resolved.enum.map(String);
  }
  if ("default" in property) {
    field.default = property.default;
  }
  return field;
}

/** List the editable fields of a settings schema, in property order. */
export function fieldsOf(schema: JsonSchema): SchemaField[] {
  return Object.entries(schema.properties ?? {}).map(([name, property]) =>
    fieldOf(schema, name, property),
  );
}

/** Map the messages of fields under `prefix` to their remaining path, first message winning. */
export function fieldErrorsByPath(err: ApiError, prefix: string): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const { field, message } of err.fields) {
    if (!field.startsWith(`${prefix}.`)) {
      continue;
    }
    const rest = field.slice(prefix.length + 1);
    errors[rest] ??= message;
  }
  return errors;
}

export interface PlacedFieldErrors {
  /** Messages by rendered field key; several messages for one key are joined. */
  errors: Record<string, string>;
  /** `path: message` for every error that matched no rendered field. */
  unplaced: string[];
}

/** The rendered field an error path under `prefix` belongs to: `groups[1]` is `groups`. */
export function settingKey(field: string, prefix: string, names: readonly string[]) {
  if (!field.startsWith(`${prefix}.`)) {
    return undefined;
  }
  const base = field.slice(prefix.length + 1).split(/[.[]/, 1)[0] ?? "";
  return names.includes(base) ? base : undefined;
}

/** Sort an error's fields into those `keyOf` maps to a rendered field and the rest. */
export function placeFieldErrors(
  err: ApiError,
  keyOf: (field: string) => string | undefined,
): PlacedFieldErrors {
  const messages: Record<string, string[]> = {};
  const unplaced: string[] = [];
  for (const { field, message } of err.fields) {
    const key = keyOf(field);
    if (key === undefined) {
      unplaced.push(`${field}: ${message}`);
    } else {
      (messages[key] ??= []).push(message);
    }
  }
  const errors = Object.fromEntries(
    Object.entries(messages).map(([key, list]) => [key, list.join("; ")]),
  );
  return { errors, unplaced };
}
