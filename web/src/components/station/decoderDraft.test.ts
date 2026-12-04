import { expect, it } from "vitest";

import { ApiError } from "@/api/client";
import type { DecoderConfig } from "@/api/types";
import { draftOf, duplicateName, placeErrors, withDraft } from "@/components/station/decoderDraft";
import type { SchemaField } from "@/lib/schema";

const tnc: DecoderConfig = {
  name: "tnc",
  driver: "kiss_tcp",
  enabled: false,
  settings: { port: 1 },
};
const bench: DecoderConfig = { name: "bench", driver: "sim", enabled: true, settings: {} };
const fields = [{ name: "port" }] as SchemaField[];

function errorOf(...entries: [string, string][]): ApiError {
  return { fields: entries.map(([field, message]) => ({ field, message })) } as ApiError;
}

it("places settings, name, and driver messages under their fields", () => {
  const placed = placeErrors(
    errorOf(
      ["decoders[1].settings.port", "bad port"],
      ["decoders[1].name", "bad name"],
      ["decoders[1].driver", "bad driver"],
    ),
    1,
    fields,
  );
  expect(placed).toEqual({
    fields: { name: "bad name", driver: "bad driver" },
    settings: { port: "bad port" },
    other: [],
  });
});

it("keeps unknown settings, unrelated paths, and other entries as form-level errors", () => {
  const placed = placeErrors(
    errorOf(
      ["decoders[0].settings.nonsense", "no such key"],
      ["decoders[0].enabled", "bad flag"],
      ["decoders[3].name", "other entry"],
      ["location", "unset"],
    ),
    0,
    fields,
  );
  expect(placed.fields).toEqual({});
  expect(placed.settings).toEqual({});
  expect(placed.other.toSorted()).toEqual([
    "decoders[3].name: other entry",
    "enabled: bad flag",
    "location: unset",
    "settings.nonsense: no such key",
  ]);
});

it("appends an added decoder enabled, with its name trimmed", () => {
  const next = withDraft([tnc], undefined, { name: " new ", driver: "sim", settings: { a: 1 } });
  expect(next).toEqual([tnc, { name: "new", driver: "sim", enabled: true, settings: { a: 1 } }]);
});

it("replaces only the edited decoder and keeps its enabled flag", () => {
  const next = withDraft([tnc, bench], tnc, { name: "renamed", driver: "sim", settings: {} });
  expect(next).toEqual([{ name: "renamed", driver: "sim", enabled: false, settings: {} }, bench]);
});

it("seeds a draft from a decoder or blank", () => {
  expect(draftOf(tnc)).toEqual({ name: "tnc", driver: "kiss_tcp", settings: { port: 1 } });
  expect(draftOf(undefined)).toEqual({ name: "", driver: "", settings: {} });
});

it("refuses another decoder's name, trimmed and case sensitive, but not its own", () => {
  expect(duplicateName([tnc, bench], undefined, " bench ")).toBe(
    "A decoder named bench already exists",
  );
  expect(duplicateName([tnc, bench], tnc, "bench")).toBeDefined();
  expect(duplicateName([tnc, bench], tnc, " tnc ")).toBeUndefined();
  expect(duplicateName([tnc, bench], undefined, "BENCH")).toBeUndefined();
});
