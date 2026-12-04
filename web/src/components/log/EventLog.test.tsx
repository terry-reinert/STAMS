import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { EventLog } from "@/components/log/EventLog";
import { StationProvider } from "@/store";
import { fakeConnector, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const recent = [
  {
    type: "catalog.updated",
    time: "2026-12-03T10:00:00Z",
    data: { source: "celestrak", records: 7 },
  },
  { type: "track.alert", time: "2026-12-03T10:01:00Z", data: { reason: "stalled" } },
];

it("merges recent and live events and filters by type", async () => {
  stubSnapshot({ routes: { "/events/recent": recent } });
  const connector = fakeConnector();
  render(
    <StationProvider connect={connector.connect}>
      <EventLog />
    </StationProvider>,
  );
  expect(await screen.findByText("celestrak: 7 records")).toBeTruthy();
  act(() =>
    connector.options().onEvent({
      type: "settings.changed",
      time: "2026-12-03T10:02:00Z",
      data: { changed: ["location"] },
    }),
  );
  expect(await screen.findByText("settings: location")).toBeTruthy();
  expect(screen.getAllByRole("row")).toHaveLength(4);

  await userEvent.click(screen.getByRole("combobox", { name: "Event type" }));
  await userEvent.click(await screen.findByRole("option", { name: "track.alert" }));
  const rows = screen.getAllByRole("row");
  expect(rows).toHaveLength(2);
  expect(within(rows[1] as HTMLElement).getByText("stalled")).toBeTruthy();
});

it("shows an empty-state row when there are no events", async () => {
  stubSnapshot({ routes: { "/events/recent": [] } });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <EventLog />
    </StationProvider>,
  );
  expect(await screen.findByText("No events yet")).toBeInTheDocument();
});

it("names the filtered type when it has no events", async () => {
  stubSnapshot({ routes: { "/events/recent": recent } });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <EventLog />
    </StationProvider>,
  );
  await screen.findByText("celestrak: 7 records");
  expect(screen.queryByText("No events yet")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("combobox", { name: "Event type" }));
  await userEvent.click(await screen.findByRole("option", { name: "device.health" }));
  expect(screen.getByText("No device.health events yet")).toBeInTheDocument();
});
