import { expect, it } from "vitest";

import { nextPass } from "@/lib/schedule";
import { scheduledPass } from "@/test/fixtures";

const NOW = Date.parse("2026-12-03T12:00:00Z");

it("names the first queued or forced row whose AOS is ahead", () => {
  const candidate = scheduledPass({ aos: "2026-12-03T12:05:00Z" });
  const forced = scheduledPass({ norad_id: 7530, status: "forced", aos: "2026-12-03T12:20:00Z" });
  const queued = scheduledPass({ norad_id: 43770, status: "queued", aos: "2026-12-03T12:40:00Z" });
  expect(nextPass([candidate, forced, queued], NOW)).toEqual(forced);
});

it("passes over a queued row whose AOS has passed", () => {
  const waiting = scheduledPass({ status: "queued", aos: "2026-12-03T11:55:00Z" });
  const later = scheduledPass({ norad_id: 43770, status: "queued", aos: "2026-12-03T13:00:00Z" });
  expect(nextPass([waiting, later], NOW)).toEqual(later);
});

it("passes over a row whose AOS is now, as the server does", () => {
  const atNow = scheduledPass({ status: "queued", aos: "2026-12-03T12:00:00Z" });
  expect(nextPass([atNow], NOW)).toBeNull();
});

it("has none when no queued or forced row is ahead", () => {
  const rows = [
    scheduledPass({ status: "running", aos: "2026-12-03T11:50:00Z" }),
    scheduledPass({ status: "skipped", aos: "2026-12-03T12:30:00Z" }),
    scheduledPass({ status: "queued", aos: "2026-12-03T11:00:00Z" }),
  ];
  expect(nextPass(rows, NOW)).toBeNull();
  expect(nextPass([], NOW)).toBeNull();
});
