import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import type { Pass, ScheduledPass, TrackStatus } from "@/api/types";
import { PassList } from "@/components/dashboard/PassList";
import { samePass } from "@/lib/passes";
import { scheduledPass } from "@/test/fixtures";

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

function mount(
  selected: Pass | null = null,
  onSelect = vi.fn(),
  track: TrackStatus | null = null,
  schedule: ScheduledPass[] = [],
) {
  render(
    <PassList
      passes={[first, second]}
      selected={selected}
      track={track}
      rowFor={(candidate) => schedule.find((row) => samePass(row, candidate))}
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

it("badges the row of the running track's pass", () => {
  const running = { state: "tracking", norad_id: 43770, aos: second.aos } as TrackStatus;
  mount(null, vi.fn(), running);
  const rows = screen.getAllByRole("option");
  expect(rows[1]).toHaveTextContent("TRACKING");
  expect(rows[0]).not.toHaveTextContent("TRACKING");
});

it("does not badge a pass whose track is idle or for another pass", () => {
  mount(null, vi.fn(), { state: "idle", norad_id: 25544, aos: first.aos } as TrackStatus);
  expect(screen.queryByText("TRACKING")).not.toBeInTheDocument();
  mount(null, vi.fn(), { state: "tracking", norad_id: 25544, aos: second.aos } as TrackStatus);
  expect(screen.queryByText("TRACKING")).not.toBeInTheDocument();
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

it("labels the list times as UTC once in the header", () => {
  mount();
  expect(screen.getByRole("heading", { name: /UTC/ })).toBeInTheDocument();
  expect(screen.getAllByText(/UTC/)).toHaveLength(1);
});

function mountEmpty(loading: boolean, extra: { query?: string; error?: string } = {}) {
  render(
    <PassList
      passes={[]}
      selected={null}
      onSelect={vi.fn()}
      minElevation={25}
      onMinElevation={vi.fn()}
      query={extra.query ?? ""}
      onQuery={vi.fn()}
      loading={loading}
      error={extra.error ?? null}
    />,
  );
}

it("says why the list is empty", () => {
  mountEmpty(false);
  expect(screen.getByText("No passes above 25° in the next 24 hours")).toBeInTheDocument();
});

it("holds the empty message while loading", () => {
  mountEmpty(true);
  expect(screen.queryByText(/No passes above/)).not.toBeInTheDocument();
});

it("moves the selection with the arrow keys and picks with Enter", async () => {
  const onSelect = mount(first);
  const rows = screen.getAllByRole("option");
  rows[0]?.focus();
  await userEvent.keyboard("{ArrowDown}");
  expect(onSelect).toHaveBeenLastCalledWith(second);
  expect(rows[1]).toHaveFocus();
  await userEvent.keyboard("{Enter}");
  expect(onSelect).toHaveBeenCalledTimes(2);
  expect(onSelect).toHaveBeenLastCalledWith(second);
});

it("does not move past either end of the list", async () => {
  const onSelect = mount(first);
  screen.getAllByRole("option")[0]?.focus();
  await userEvent.keyboard("{ArrowUp}");
  expect(onSelect).toHaveBeenLastCalledWith(first);
});

it("words the empty message for a search that filtered everything", () => {
  mountEmpty(false, { query: "zzz" });
  expect(screen.getByText('No passes match "zzz" above 25°')).toBeInTheDocument();
});

it("does not claim an empty window when the request failed", () => {
  mountEmpty(false, { error: "service unreachable" });
  expect(screen.queryByText(/No passes/)).not.toBeInTheDocument();
});

it("moves from the focused row rather than the selected one", async () => {
  const onSelect = mount(first);
  screen.getAllByRole("option")[1]?.focus();
  await userEvent.keyboard("{ArrowUp}");
  expect(onSelect).toHaveBeenLastCalledWith(first);
  expect(screen.getAllByRole("option")[0]).toHaveFocus();
});

it("leaves the selection alone when arrows are pressed in the elevation input", async () => {
  const onSelect = mount(first);
  screen.getByLabelText("Minimum elevation").focus();
  await userEvent.keyboard("{ArrowDown}{ArrowUp}");
  expect(onSelect).not.toHaveBeenCalled();
});

function scheduleOf(
  ...rows: Array<[Pass, ScheduledPass["status"]] | [Pass, ScheduledPass["status"], string]>
) {
  return rows.map(([base, status, reason]) =>
    scheduledPass({ ...base, status, reason: reason ?? null }),
  );
}

it("shows queued and forced badges, queued with the accent outline", () => {
  mount(null, vi.fn(), null, scheduleOf([first, "queued"], [second, "forced"]));
  const rows = screen.getAllByRole("option");
  expect(rows[0]).toHaveTextContent("QUEUED");
  expect(rows[1]).toHaveTextContent("FORCED");
  expect(screen.getByText("QUEUED").className).toContain("text-accent");
  expect(screen.getByText("QUEUED").className).toContain("border-accent-edge");
});

it("shows a skipped badge on the skipped row only", () => {
  mount(null, vi.fn(), null, scheduleOf([first, "skipped", "overlap"]));
  const rows = screen.getAllByRole("option");
  expect(rows[0]).toHaveTextContent("SKIPPED");
  expect(rows[1]).not.toHaveTextContent("SKIPPED");
});

it("skipped badge carries the reason as title", () => {
  mount(null, vi.fn(), null, scheduleOf([first, "skipped", "below minimum elevation"]));
  expect(screen.getByText("SKIPPED")).toHaveAttribute("title", "below minimum elevation");
});

it("shows no badge for candidate or done passes", () => {
  mount(null, vi.fn(), null, scheduleOf([first, "candidate"], [second, "done"]));
  expect(screen.queryByText(/QUEUED|FORCED|SKIPPED|RUNNING/)).not.toBeInTheDocument();
});

it("tracking badge wins over running", () => {
  const running = { state: "tracking", norad_id: 25544, aos: first.aos } as TrackStatus;
  mount(null, vi.fn(), running, scheduleOf([first, "running"]));
  const rows = screen.getAllByRole("option");
  expect(rows[0]).toHaveTextContent("TRACKING");
  expect(rows[0]).not.toHaveTextContent("RUNNING");
});

/** The same instant as `aos`, moved by `ms` milliseconds. */
function shifted(aos: string, ms: number): string {
  return new Date(Date.parse(aos) + ms).toISOString();
}

it("badges a row whose schedule AOS differs by a few hundred milliseconds", () => {
  const drifted = [
    scheduledPass({ ...first, aos: shifted(first.aos, 340), status: "queued" }),
    scheduledPass({ ...second, aos: shifted(second.aos, -420), status: "forced" }),
  ];
  mount(null, vi.fn(), null, drifted);
  const rows = screen.getAllByRole("option");
  expect(rows[0]).toHaveTextContent("QUEUED");
  expect(rows[1]).toHaveTextContent("FORCED");
});

it("does not badge a row whose schedule AOS differs by more than a second", () => {
  mount(null, vi.fn(), null, [
    scheduledPass({ ...first, aos: shifted(first.aos, 1500), status: "queued" }),
  ]);
  expect(screen.queryByText("QUEUED")).not.toBeInTheDocument();
});

it("shows TRACKING when the track's AOS differs by a few hundred milliseconds", () => {
  const running = {
    state: "tracking",
    norad_id: 25544,
    aos: shifted(first.aos, 250),
  } as TrackStatus;
  mount(null, vi.fn(), running);
  expect(screen.getAllByRole("option")[0]).toHaveTextContent("TRACKING");
});

it("does not show TRACKING when the track's AOS differs by more than a second", () => {
  const running = {
    state: "tracking",
    norad_id: 25544,
    aos: shifted(first.aos, -1200),
  } as TrackStatus;
  mount(null, vi.fn(), running);
  expect(screen.queryByText("TRACKING")).not.toBeInTheDocument();
});
