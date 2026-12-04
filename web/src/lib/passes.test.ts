import { expect, it } from "vitest";

import type { Pass } from "@/api/types";
import { filterPasses, samePass } from "@/lib/passes";

const NOW = new Date("2026-12-03T12:00:00Z");

function pass(overrides: Partial<Pass>): Pass {
  return {
    norad_id: 25544,
    name: "ISS (ZARYA)",
    aos: "2026-12-03T12:10:00Z",
    los: "2026-12-03T12:20:00Z",
    max_elevation_deg: 40,
    ...overrides,
  } as Pass;
}

const opts = { query: "", minElevation: 0, now: NOW };

it("drops a pass whose los is before now", () => {
  const gone = pass({ los: "2026-12-03T11:59:00Z" });
  expect(filterPasses([gone, pass({})], opts)).toHaveLength(1);
});

it("keeps a pass in progress", () => {
  const live = pass({ aos: "2026-12-03T11:55:00Z", los: "2026-12-03T12:05:00Z" });
  expect(filterPasses([live], opts)).toEqual([live]);
});

it("filters by minimum elevation, keeping equal", () => {
  const low = pass({ max_elevation_deg: 9.9 });
  const edge = pass({ max_elevation_deg: 10 });
  expect(filterPasses([low, edge], { ...opts, minElevation: 10 })).toEqual([edge]);
});

it("matches the query against the name, ignoring case and spaces around it", () => {
  const iss = pass({});
  const other = pass({ norad_id: 43770, name: "AO-91" });
  expect(filterPasses([iss, other], { ...opts, query: "  zarya " })).toEqual([iss]);
});

it("matches the query against the catalog number", () => {
  const iss = pass({});
  const other = pass({ norad_id: 43770, name: "AO-91" });
  expect(filterPasses([iss, other], { ...opts, query: "4377" })).toEqual([other]);
});

it("keeps every pass for an empty query", () => {
  expect(filterPasses([pass({}), pass({ norad_id: 1 })], { ...opts, query: "  " })).toHaveLength(2);
});

const AOS = "2026-12-03T12:10:00.229382Z";

it("treats passes of one satellite with AOS a few hundred milliseconds apart as the same", () => {
  const predicted = { norad_id: 25544, aos: AOS };
  expect(samePass(predicted, { norad_id: 25544, aos: "2026-12-03T12:10:00.215984Z" })).toBe(true);
  expect(samePass(predicted, { norad_id: 25544, aos: "2026-12-03T12:09:59.6Z" })).toBe(true);
});

it("matches AOS exactly one second apart and not more", () => {
  const predicted = { norad_id: 25544, aos: "2026-12-03T12:10:00Z" };
  expect(samePass(predicted, { norad_id: 25544, aos: "2026-12-03T12:10:01Z" })).toBe(true);
  expect(samePass(predicted, { norad_id: 25544, aos: "2026-12-03T12:10:01.001Z" })).toBe(false);
});

it("never matches another satellite, a missing pass, or a missing AOS", () => {
  const predicted = { norad_id: 25544, aos: AOS };
  expect(samePass(predicted, { norad_id: 43770, aos: AOS })).toBe(false);
  expect(samePass(null, predicted)).toBe(false);
  expect(samePass(predicted, null)).toBe(false);
  expect(samePass({ norad_id: null, aos: AOS }, { norad_id: null, aos: AOS })).toBe(false);
  expect(samePass({ norad_id: 25544, aos: null }, predicted)).toBe(false);
  expect(samePass(predicted, { norad_id: 25544, aos: "not a time" })).toBe(false);
});
