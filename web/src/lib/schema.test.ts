import { expect, it } from "vitest";

import { ApiError } from "@/api/client";
import { fieldErrorsByPath, fieldsOf } from "@/lib/schema";
import type { JsonSchema, SchemaField } from "@/lib/schema";
import fixture from "@/lib/schema.fixture.json";

const hamlib = fixture.hamlib_net as JsonSchema;
const sim = fixture.sim as JsonSchema;

function field(schema: JsonSchema, name: string): SchemaField | undefined {
  return fieldsOf(schema).find((candidate) => candidate.name === name);
}

it("lists every property in schema order", () => {
  expect(fieldsOf(hamlib).map((f) => f.name)).toEqual([
    "host",
    "port",
    "timeout_s",
    "profile",
    "full_duplex",
    "coverage_mhz",
  ]);
});

it("resolves an enum reference into its options", () => {
  expect(field(hamlib, "profile")).toMatchObject({
    kind: "enum",
    options: ["hamlib", "sdrpp", "gqrx", "sdroxide"],
    default: "hamlib",
    required: false,
    title: "Profile",
  });
});

it("treats an optional integer as a non-required integer", () => {
  expect(field(hamlib, "port")).toMatchObject({
    kind: "integer",
    required: false,
    title: "Port",
    default: null,
  });
});

it("keeps a boolean with its default", () => {
  expect(field(sim, "full_duplex")).toMatchObject({ kind: "boolean", default: true });
});

it("edits arrays as JSON", () => {
  expect(field(sim, "coverage_mhz")).toMatchObject({
    kind: "json",
    default: [
      [144, 148],
      [430, 450],
    ],
  });
});

it("maps strings and numbers to their kinds", () => {
  expect(field(hamlib, "host")?.kind).toBe("string");
  expect(field(hamlib, "timeout_s")?.kind).toBe("number");
});

it("marks fields listed as required", () => {
  const schema: JsonSchema = {
    properties: { device: { type: "string", title: "Device" } },
    required: ["device"],
  };
  expect(field(schema, "device")).toMatchObject({ required: true, kind: "string" });
});

it("edits a union of several types as JSON", () => {
  const schema: JsonSchema = {
    properties: { value: { anyOf: [{ type: "integer" }, { type: "string" }] } },
  };
  expect(field(schema, "value")?.kind).toBe("json");
});

it("returns no fields for a schema without properties", () => {
  expect(fieldsOf({})).toEqual([]);
});

it("maps error paths under the prefix to field names", () => {
  const error = new ApiError(422, "Unprocessable Entity", [
    { field: "body.settings.port", message: "must be 1-65535" },
    { field: "body.name", message: "required" },
    { field: "body.settingsx", message: "not a settings field" },
  ]);
  expect(fieldErrorsByPath(error, "body.settings")).toEqual({ port: "must be 1-65535" });
  expect(fieldErrorsByPath(error, "body")).toEqual({
    "settings.port": "must be 1-65535",
    name: "required",
    settingsx: "not a settings field",
  });
});

it("keeps the first message for a repeated field", () => {
  const error = new ApiError(422, "Unprocessable Entity", [
    { field: "body.settings.port", message: "first" },
    { field: "body.settings.port", message: "second" },
  ]);
  expect(fieldErrorsByPath(error, "body.settings")).toEqual({ port: "first" });
});
