import { describe, expect, it } from "vitest";

import {
  formatAge,
  formatCountdown,
  formatDeg,
  formatDuration,
  formatHexPreview,
  formatHzOffset,
  formatMhz,
  formatUtcDate,
  formatUtcTime,
  parseMhz,
} from "@/lib/format";

describe("formatMhz", () => {
  it.each([
    [145952300, "145.952.300"],
    [7000, "0.007.000"],
    [0, "0.000.000"],
  ])("formats %d as %s", (hz, expected) => {
    expect(formatMhz(hz)).toBe(expected);
  });
});

describe("formatHzOffset", () => {
  it.each([
    [-2700, "−2.7 kHz"],
    [45, "+45 Hz"],
    [0, "0 Hz"],
    [-45, "−45 Hz"],
    [2000, "+2 kHz"],
  ])("formats %d as %s", (hz, expected) => {
    expect(formatHzOffset(hz)).toBe(expected);
  });
});

describe("formatDeg", () => {
  it.each([
    [143.24, undefined, "143.2°"],
    [5, 0, "5°"],
    [12.345, 2, "12.35°"],
  ])("formats %d with %s decimals as %s", (deg, decimals, expected) => {
    expect(formatDeg(deg, decimals)).toBe(expected);
  });
});

describe("formatUtcTime", () => {
  it("shows the UTC clock time", () => {
    expect(formatUtcTime("2026-12-03T17:40:10Z")).toBe("17:40:10");
    expect(formatUtcTime("2026-12-03T19:40:10+02:00")).toBe("17:40:10");
  });
});

describe("formatUtcDate", () => {
  it("shows the UTC calendar date", () => {
    expect(formatUtcDate("2026-12-03T17:40:10Z")).toBe("2026-12-03");
    expect(formatUtcDate("2026-12-04T01:40:10+02:00")).toBe("2026-12-03");
  });
});

describe("formatCountdown", () => {
  it.each([
    [590, "9m 50s"],
    [3720, "1h 02m"],
    [5, "5s"],
    [-1, "now"],
  ])("formats %d as %s", (seconds, expected) => {
    expect(formatCountdown(seconds)).toBe(expected);
  });
});

describe("formatDuration", () => {
  it.each([
    [1140, "19m"],
    [59, "59s"],
    [3900, "1h 05m"],
  ])("formats %d as %s", (seconds, expected) => {
    expect(formatDuration(seconds)).toBe(expected);
  });
});

describe("formatAge", () => {
  const now = new Date("2026-12-03T12:00:00Z");
  it.each([
    ["2026-12-03T10:00:00Z", "2h ago"],
    ["2026-12-03T11:55:00Z", "5m ago"],
    ["2026-11-30T12:00:00Z", "3d ago"],
    ["2026-12-03T11:59:30Z", "just now"],
    [null, "never"],
  ])("formats %s as %s", (iso, expected) => {
    expect(formatAge(iso, now)).toBe(expected);
  });
});

describe("parseMhz", () => {
  it.each([
    ["145.950", 145950000],
    ["145,950", 145950000],
    ["145.", 145000000],
    ["145.9500004", 145950000],
    ["", null],
    ["abc", null],
    ["-1", null],
  ])("parses %j as %s", (text, expected) => {
    expect(parseMhz(text)).toBe(expected);
  });
});

describe("formatHexPreview", () => {
  it("pairs the bytes and marks a frame longer than 32 bytes", () => {
    expect(formatHexPreview("c0ffee")).toBe("c0 ff ee");
    expect(formatHexPreview("0a".repeat(33))).toBe(`${Array(32).fill("0a").join(" ")} …`);
    expect(formatHexPreview("")).toBe("");
  });
});
