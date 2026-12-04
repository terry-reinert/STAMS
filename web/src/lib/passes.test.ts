import { expect, it } from "vitest";

import type { Pass } from "@/api/types";
import { filterPasses } from "@/lib/passes";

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
