import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { StationProvider, useStation } from "@/store";
import { callsTo, device, fakeConnector, settings, stubSnapshot } from "@/test/fixtures";

afterEach(() => vi.unstubAllGlobals());

function Probe() {
  const { state, settings: loaded } = useStation();
  return (
    <div>
      <span data-testid="count">{Object.keys(state.devices).length}</span>
      <span data-testid="rig">{state.devices["rig"]?.health.state ?? "none"}</span>
      <span data-testid="settings">{loaded?.location?.name ?? "none"}</span>
      <span data-testid="settings-version">{state.settingsVersion}</span>
    </div>
  );
}

function mount(connector = fakeConnector()) {
  render(
    <StationProvider connect={connector.connect}>
      <Probe />
    </StationProvider>,
  );
  return connector;
}

it("loads devices and settings on mount", async () => {
  stubSnapshot({ devices: [device("rig", "connected")], settings: settings("Home") });
  mount();
  await waitFor(() => expect(screen.getByTestId("count")).toHaveTextContent("1"));
  expect(screen.getByTestId("settings")).toHaveTextContent("Home");
});

it("applies a device.health event to the device", async () => {
  stubSnapshot({ devices: [device("rig", "connected")] });
  const connector = mount();
  await waitFor(() => expect(screen.getByTestId("rig")).toHaveTextContent("connected"));
  act(() => {
    connector.options().onEvent({
      type: "device.health",
      time: "2026-12-03T00:00:00Z",
      data: { name: "rig", state: "faulted", message: "x", since: "", last_value: null },
    });
  });
  expect(screen.getByTestId("rig")).toHaveTextContent("faulted");
});

it("refetches the snapshot when the socket reconnects", async () => {
  const fetchMock = stubSnapshot();
  const connector = mount();
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/track")).toBe(1));
  act(() => connector.options().onStatus("disconnected"));
  act(() => connector.options().onStatus("connected"));
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/track")).toBe(2));
});

it("reloads settings and devices when settings change", async () => {
  const fetchMock = stubSnapshot({ settings: settings("Home") });
  const connector = mount();
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/settings")).toBe(1));
  act(() => {
    connector.options().onEvent({
      type: "settings.changed",
      time: "2026-12-03T00:00:00Z",
      data: { changed: ["devices"] },
    });
  });
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/settings")).toBe(2));
  expect(callsTo(fetchMock, "/api/v1/devices")).toBe(2);
});
