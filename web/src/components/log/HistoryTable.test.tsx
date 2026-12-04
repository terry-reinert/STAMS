import { act, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { PassRecord } from "@/api/types";
import { HistoryTable } from "@/components/log/HistoryTable";
import { StationProvider } from "@/store";
import { callsTo, fakeConnector, stubSnapshot, track } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const pass: PassRecord = {
  id: 1,
  norad_id: 25544,
  name: "ISS",
  transponder_uuid: "abcdef0123456789",
  devices: { rotator: "g5500", downlink: "ic9100", "follower:sdr": "usrp" },
  aos: "2026-12-03T17:40:10Z",
  los: "2026-12-03T17:50:10Z",
  max_elevation_deg: 62.34,
  outcome: "completed",
  outcome_reason: "los",
  command_count: 410,
  retune_count: 12,
  frames: 0,
};

it("shows a pass with devices, truncated transponder, and outcome", async () => {
  stubSnapshot({ routes: { "/history": [pass, { ...pass, id: 2, outcome: null }] } });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <HistoryTable />
    </StationProvider>,
  );
  expect(await screen.findAllByText("2026-12-03 17:40:10")).toHaveLength(2);
  expect(screen.getAllByText("rotator: g5500, downlink: ic9100, follower:sdr: usrp")).toHaveLength(
    2,
  );
  expect(screen.getAllByTitle("abcdef0123456789")[0]?.textContent).toBe("abcdef01");
  expect(screen.getAllByText("62.3°")).toHaveLength(2);
  expect(screen.getByText("completed").className).toContain("text-accent");
  expect(screen.getByText("running").className).toContain("text-muted");
});

it("reloads when the track finishes", async () => {
  const fetchMock = stubSnapshot({ routes: { "/history": [pass] } });
  const connector = fakeConnector();
  render(
    <StationProvider connect={connector.connect}>
      <HistoryTable />
    </StationProvider>,
  );
  await screen.findByText("ISS");
  const before = callsTo(fetchMock, "/api/v1/history?limit=100");
  act(() =>
    connector.options().onEvent({
      type: "track.state",
      time: "2026-12-03T17:50:10Z",
      data: track("done"),
    }),
  );
  await vi.waitFor(() => expect(callsTo(fetchMock, "/api/v1/history?limit=100")).toBe(before + 1));
});

it("shows an empty-state row when no pass is recorded", async () => {
  stubSnapshot({ routes: { "/history": [] } });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <HistoryTable />
    </StationProvider>,
  );
  expect(await screen.findByText("No passes recorded")).toBeInTheDocument();
});

it("shows no empty-state row before the history loads or when passes exist", async () => {
  stubSnapshot({ routes: { "/history": [pass] } });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <HistoryTable />
    </StationProvider>,
  );
  expect(screen.queryByText("No passes recorded")).not.toBeInTheDocument();
  await screen.findByText("ISS");
  expect(screen.queryByText("No passes recorded")).not.toBeInTheDocument();
});

it("renders a skipped outcome muted", async () => {
  stubSnapshot({
    routes: { "/history": [{ ...pass, outcome: "skipped", outcome_reason: "overlap" }] },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <HistoryTable />
    </StationProvider>,
  );
  const outcome = await screen.findByText("skipped");
  expect(outcome.className).toContain("text-muted-foreground");
  expect(outcome.className).toContain("italic");
});
