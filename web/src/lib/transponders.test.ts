import { expect, it } from "vitest";

import { isOverridden, rangeText, transponderSummary } from "@/lib/transponders";
import { satellite, transponder } from "@/test/fixtures";

const named = (names: string[]) => names.map((name) => transponder(name, name));

it("summarises no transponders as none", () => {
  expect(transponderSummary([])).toBe("none");
});

it("joins up to three descriptions", () => {
  expect(transponderSummary(named(["FM voice", "APRS"]))).toBe("FM voice, APRS");
});

it("shows three descriptions then the remaining count", () => {
  expect(transponderSummary(named(["a", "b", "c", "d", "e"]))).toBe("a, b, c +2");
});

it("finds an override by uuid", () => {
  const config = satellite(25544, "ISS").config;
  config.transponders = [{ uuid: "u1" }];
  expect(isOverridden(config, "u1")).toBe(true);
  expect(isOverridden(config, "u2")).toBe(false);
});

it("writes one frequency for equal or single edges", () => {
  expect(rangeText(145_950_000, 145_950_000)).toBe("145.950.000");
  expect(rangeText(null, 145_950_000)).toBe("145.950.000");
  expect(rangeText(145_950_000, null)).toBe("145.950.000");
});

it("writes a range for two edges and a dash for none", () => {
  expect(rangeText(145_925_000, 145_975_000)).toBe("145.925.000–145.975.000");
  expect(rangeText(null, null)).toBe("—");
});
