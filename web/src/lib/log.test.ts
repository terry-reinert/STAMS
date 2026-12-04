import { expect, it } from "vitest";

import type { StationEvent } from "@/api/types";
import { mergeEvents } from "@/lib/log";

const event = (time: string, type: string, data: unknown = {}): StationEvent => ({
  time,
  type,
  data,
});

it("keeps an event present in both lists once", () => {
  const shared = event("2026-12-03T10:00:00Z", "track.alert", { reason: "stalled" });
  const merged = mergeEvents([shared], [{ ...shared }]);
  expect(merged).toHaveLength(1);
});

it("orders newest first", () => {
  const old = event("2026-12-03T10:00:00Z", "catalog.updated", { source: "a" });
  const mid = event("2026-12-03T10:05:00Z", "track.alert", { reason: "x" });
  const fresh = event("2026-12-03T10:10:00Z", "settings.changed", { changed: [] });
  expect(mergeEvents([old, mid], [fresh])).toEqual([fresh, mid, old]);
});

it("keeps events with the same time and type but different data", () => {
  const a = event("2026-12-03T10:00:00Z", "track.alert", { reason: "a" });
  const b = event("2026-12-03T10:00:00Z", "track.alert", { reason: "b" });
  expect(mergeEvents([a, b], [])).toEqual([a, b]);
});
