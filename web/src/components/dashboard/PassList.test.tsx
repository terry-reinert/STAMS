import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import type { Pass } from "@/api/types";
import { PassList } from "@/components/dashboard/PassList";

function pass(overrides: Partial<Pass>): Pass {
  return {
    norad_id: 25544,
    name: "ISS",
    aos: "2026-12-03T12:10:00Z",
    los: "2026-12-03T12:29:00Z",
    duration_s: 19 * 60,
    max_elevation_deg: 61,
    stale: false,
    ...overrides,
  } as Pass;
}

const first = pass({});
const second = pass({ norad_id: 43770, name: "AO-91", aos: "2026-12-03T13:00:00Z", stale: true });

function mount(selected: Pass | null = null, onSelect = vi.fn()) {
  render(
    <PassList
      passes={[first, second]}
      selected={selected}
      onSelect={onSelect}
      minElevation={10}
      onMinElevation={vi.fn()}
      query=""
      onQuery={vi.fn()}
    />,
  );
  return onSelect;
}

it("renders one row per pass with name, AOS time, duration, and peak", () => {
  mount();
  const rows = screen.getAllByRole("option");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent("ISS");
  expect(rows[0]).toHaveTextContent("12:10");
  expect(rows[0]).toHaveTextContent("19m");
  expect(rows[0]).toHaveTextContent("max 61°");
});

it("marks only the selected row", () => {
  mount(second);
  const rows = screen.getAllByRole("option");
  expect(rows[0]).toHaveAttribute("aria-selected", "false");
  expect(rows[1]).toHaveAttribute("aria-selected", "true");
});

it("calls onSelect with the clicked pass", async () => {
  const onSelect = mount();
  await userEvent.click(screen.getByRole("option", { name: /AO-91/ }));
  expect(onSelect).toHaveBeenCalledWith(second);
});

it("badges a stale pass", () => {
  mount();
  const rows = screen.getAllByRole("option");
  expect(rows[1]).toHaveTextContent("STALE");
  expect(rows[0]).not.toHaveTextContent("STALE");
});

it("reports a typed minimum elevation and query", async () => {
  const onMinElevation = vi.fn();
  const onQuery = vi.fn();
  render(
    <PassList
      passes={[]}
      selected={null}
      onSelect={vi.fn()}
      minElevation={10}
      onMinElevation={onMinElevation}
      query=""
      onQuery={onQuery}
    />,
  );
  await userEvent.type(screen.getByLabelText("Search passes"), "a");
  expect(onQuery).toHaveBeenCalledWith("a");
  await userEvent.type(screen.getByLabelText("Minimum elevation"), "5");
  expect(onMinElevation).toHaveBeenCalledWith(105);
});
