import { expect, it } from "vitest";

import { polarToXy } from "@/lib/sky";

it("puts north at the top", () => {
  const { x, y } = polarToXy(0, 0, 100);
  expect(x).toBeCloseTo(0);
  expect(y).toBeCloseTo(-100);
});

it("puts east on the right", () => {
  const { x, y } = polarToXy(90, 0, 100);
  expect(x).toBeCloseTo(100);
  expect(y).toBeCloseTo(0);
});

it("puts the zenith at the origin", () => {
  const { x, y } = polarToXy(123, 90, 100);
  expect(x).toBeCloseTo(0);
  expect(y).toBeCloseTo(0);
});

it("puts 45 degrees of elevation at half the radius", () => {
  const { x, y } = polarToXy(180, 45, 100);
  expect(x).toBeCloseTo(0);
  expect(y).toBeCloseTo(50);
});
