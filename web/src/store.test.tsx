import { act, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";

import type { StationEvent } from "@/api/types";
import { StationProvider, useStation, useTrack } from "@/store";
import {
  callsTo,
  decoder,
  device,
  fakeConnector,
  settings,
  stubSnapshot,
  track,
} from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function Probe() {
  const { state, settings: loaded } = useStation();
  return (
    <div>
      <span data-testid="count">{Object.keys(state.devices).length}</span>
      <span data-testid="rig">{state.devices["rig"]?.health.state ?? "none"}</span>
      <span data-testid="decoders">{Object.keys(state.decoders).join(",")}</span>
      <span data-testid="settings">{loaded?.location?.name ?? "none"}</span>
      <span data-testid="settings-version">{state.settingsVersion}</span>
    </div>
  );
}

type Fetch = (path: string, init?: RequestInit) => Promise<Response>;

/** Hold every reply to `path` until the test releases it, oldest first; `failFirst` 500s one. */
function hold(fetchMock: ReturnType<typeof vi.fn>, path: string, failFirst = false): () => void {
  const base = fetchMock.getMockImplementation() as Fetch;
  const held: (() => void)[] = [];
  let failing = failFirst;
  fetchMock.mockImplementation((requested: string, init?: RequestInit) => {
    if (requested !== path) {
      return base(requested, init);
    }
    const reply = failing ? Promise.resolve(new Response("{}", { status: 500 })) : null;
    failing = false;
    return new Promise<Response>((resolve) => {
      held.push(() => resolve(reply ?? base(requested, init)));
    });
  });
  return () => held.shift()?.();
}

const holdTrack = (fetchMock: ReturnType<typeof vi.fn>): (() => void) =>
  hold(fetchMock, "/api/v1/track");

function health(name: string, state: string): StationEvent {
  return {
    type: "device.health",
    time: "2026-12-03T00:00:00Z",
    data: { name, state, message: "", since: "", last_value: null },
  };
}

function TrackOnly() {
  return <span data-testid="track">{useTrack()?.state ?? "none"}</span>;
}

let refreshNow: () => Promise<void> = () => Promise.resolve();

function Refresher() {
  refreshNow = useStation().refresh;
  return null;
}

function mount(connector = fakeConnector()) {
  render(
    <StationProvider connect={connector.connect}>
      <Probe />
      <Refresher />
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

it("loads decoders into the snapshot", async () => {
  stubSnapshot({ decoders: [decoder("dec", "connected")] });
  mount();
  await waitFor(() => expect(screen.getByTestId("decoders")).toHaveTextContent("dec"));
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

it("keeps an event that arrives while a snapshot is in flight", async () => {
  const fetchMock = stubSnapshot({ devices: [device("rig", "connected")] });
  const release = holdTrack(fetchMock);
  const connector = mount();
  act(() => connector.options().onEvent(health("rig", "faulted")));
  await act(async () => release());
  await waitFor(() => expect(screen.getByTestId("rig")).toHaveTextContent("faulted"));
});

it("runs a refresh asked for during a flight once more after it lands", async () => {
  const fetchMock = stubSnapshot();
  const base = fetchMock.getMockImplementation() as Fetch;
  let devicesServed = 0;
  fetchMock.mockImplementation((path: string, init?: RequestInit) => {
    if (path !== "/api/v1/devices") {
      return base(path, init);
    }
    devicesServed += 1;
    const state = devicesServed === 1 ? "connected" : "faulted";
    return Promise.resolve(new Response(JSON.stringify([device("rig", state)])));
  });
  const release = holdTrack(fetchMock);
  mount();
  let done: Promise<unknown> = Promise.resolve();
  act(() => {
    done = Promise.all([refreshNow(), refreshNow()]);
  });
  await act(async () => release());
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/track")).toBe(2));
  await act(async () => release());
  await act(async () => done);
  expect(callsTo(fetchMock, "/api/v1/track")).toBe(2);
  expect(screen.getByTestId("rig")).toHaveTextContent("faulted");
});

it("shares the mount snapshot with a socket that opens right away", async () => {
  const fetchMock = stubSnapshot({ devices: [device("rig", "connected")] });
  const connector = mount();
  act(() => connector.options().onStatus("connected"));
  await waitFor(() => expect(screen.getByTestId("rig")).toHaveTextContent("connected"));
  expect(callsTo(fetchMock, "/api/v1/track")).toBe(1);
  expect(callsTo(fetchMock, "/api/v1/devices")).toBe(1);
});

it("refetches the snapshot when the socket reconnects", async () => {
  const fetchMock = stubSnapshot({ devices: [device("rig", "connected")] });
  const connector = mount();
  await waitFor(() => expect(screen.getByTestId("rig")).toHaveTextContent("connected"));
  act(() => connector.options().onStatus("disconnected"));
  act(() => connector.options().onStatus("connected"));
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/track")).toBe(2));
});

it("refetches after a flight that a reconnect interrupts", async () => {
  const fetchMock = stubSnapshot({ devices: [device("rig", "connected")] });
  const connector = mount();
  act(() => connector.options().onStatus("connected"));
  await waitFor(() => expect(screen.getByTestId("rig")).toHaveTextContent("connected"));
  const release = holdTrack(fetchMock);
  act(() => void refreshNow());
  act(() => connector.options().onStatus("disconnected"));
  act(() => connector.options().onStatus("connected"));
  await act(async () => release());
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/track")).toBe(3));
  await act(async () => release());
});

it("does not re-render station consumers on a track tick", async () => {
  stubSnapshot({ devices: [device("rig", "connected")] });
  let stationRenders = 0;
  function StationOnly() {
    useStation();
    stationRenders += 1;
    return null;
  }
  const connector = fakeConnector();
  render(
    <StationProvider connect={connector.connect}>
      <Probe />
      <StationOnly />
      <TrackOnly />
    </StationProvider>,
  );
  await waitFor(() => expect(screen.getByTestId("track")).toHaveTextContent("idle"));
  await waitFor(() => expect(screen.getByTestId("rig")).toHaveTextContent("connected"));
  const before = stationRenders;
  act(() => {
    connector.options().onEvent({
      type: "track.tick",
      time: "2026-12-03T00:00:00Z",
      data: track("tracking"),
    });
  });
  expect(screen.getByTestId("track")).toHaveTextContent("tracking");
  expect(stationRenders).toBe(before);
});

it("keeps a health event that arrives during a settings reload", async () => {
  const fetchMock = stubSnapshot({ devices: [device("rig", "connected")] });
  const connector = mount();
  await waitFor(() => expect(screen.getByTestId("rig")).toHaveTextContent("connected"));
  const release = hold(fetchMock, "/api/v1/devices");
  act(() => {
    connector.options().onEvent({
      type: "settings.changed",
      time: "2026-12-03T00:00:00Z",
      data: { changed: ["devices"] },
    });
  });
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/devices")).toBe(2));
  act(() => connector.options().onEvent(health("rig", "faulted")));
  await act(async () => release());
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/track")).toBe(2));
  expect(screen.getByTestId("rig")).toHaveTextContent("faulted");
});

it("runs a queued refresh after a flight that fails", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  const fetchMock = stubSnapshot({ devices: [device("rig", "connected")] });
  const release = hold(fetchMock, "/api/v1/track", true);
  mount();
  act(() => void refreshNow());
  await act(async () => release());
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/track")).toBe(2));
  await act(async () => release());
  await waitFor(() => expect(screen.getByTestId("rig")).toHaveTextContent("connected"));
  expect(error).toHaveBeenCalledTimes(1);
});

it("reports a failed snapshot once to every caller that shared it", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  const fetchMock = stubSnapshot();
  const release = hold(fetchMock, "/api/v1/track", true);
  const connector = mount();
  act(() => connector.options().onStatus("connected"));
  await act(async () => release());
  await waitFor(() => expect(error).toHaveBeenCalled());
  await act(async () => {});
  expect(error).toHaveBeenCalledTimes(1);
  expect(callsTo(fetchMock, "/api/v1/track")).toBe(1);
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

it("leaves the station view as it was when a telemetry frame arrives", async () => {
  stubSnapshot({ devices: [device("rig", "connected")] });
  const views: unknown[] = [];
  function Capture() {
    views.push(useStation().state);
    return null;
  }
  const connector = fakeConnector();
  render(
    <StationProvider connect={connector.connect}>
      <Capture />
    </StationProvider>,
  );
  await waitFor(() => expect(views.length).toBeGreaterThan(1));
  const before = views.length;
  const last = views.at(-1);
  act(() =>
    connector.options().onEvent({
      type: "telemetry.frame",
      time: "2026-12-03T00:00:00Z",
      data: {
        id: 1,
        pass_id: null,
        norad_id: null,
        source: "s",
        received_at: "",
        raw_hex: "",
        length: 0,
        decoded: null,
      },
    }),
  );
  expect(views.length).toBe(before);
  expect(views.at(-1)).toBe(last);
});
