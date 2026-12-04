import { vi } from "vitest";

import type {
  DeviceOut,
  DeviceState,
  Settings,
  SourceStatus,
  TrackState,
  TrackStatus,
} from "@/api/types";
import type { ConnectOptions } from "@/lib/ws";

export function device(name: string, state: DeviceState): DeviceOut {
  return {
    config: {
      name,
      driver: "sim",
      settings: {},
      roles: [],
      coverage: null,
      az_offset_deg: 0,
      el_offset_deg: 0,
    },
    health: { state, message: "", since: "2026-12-03T00:00:00Z", last_value: null },
    capabilities: {
      full_duplex: false,
      sat_mode: false,
      ptt: false,
      vfo_readback: false,
      subtone: false,
      modes: [],
      min_step_hz: 1,
      coverage: {},
    },
  };
}

export function source(name: string): SourceStatus {
  return { name, last_ok: null, last_attempt: null, last_error: null, halted: false, message: "" };
}

export function track(state: TrackState): TrackStatus {
  return { state, tuning: "full", followers: [], retune_count: 0 } as unknown as TrackStatus;
}

export function settings(locationName: string | null): Settings {
  const location =
    locationName === null
      ? null
      : { name: locationName, latitude: 0, longitude: 0, elevation_m: 0 };
  return { location } as unknown as Settings;
}

export interface Snapshot {
  track?: TrackStatus;
  devices?: DeviceOut[];
  sources?: SourceStatus[];
  settings?: Settings;
}

export function stubSnapshot(snapshot: Snapshot = {}): ReturnType<typeof vi.fn> {
  const routes: Record<string, unknown> = {
    "/api/v1/track": snapshot.track ?? track("idle"),
    "/api/v1/devices": snapshot.devices ?? [],
    "/api/v1/sources": snapshot.sources ?? [],
    "/api/v1/settings": snapshot.settings ?? settings(null),
  };
  const fetchMock = vi.fn((path: string, init?: RequestInit) => {
    if (init?.method === "DELETE" || init?.method === "POST") {
      return Promise.resolve(new Response(null, { status: 204 }));
    }
    const body = routes[path];
    return Promise.resolve(
      body === undefined
        ? new Response("{}", { status: 404 })
        : new Response(JSON.stringify(body), { status: 200 }),
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

export interface FakeConnector {
  connect: (options: ConnectOptions) => () => void;
  options: () => ConnectOptions;
}

export function fakeConnector(): FakeConnector {
  let captured: ConnectOptions | null = null;
  return {
    connect: (options) => {
      captured = options;
      return () => {};
    },
    options: () => {
      if (captured === null) {
        throw new Error("connect was not called");
      }
      return captured;
    },
  };
}

export function callsTo(fetchMock: ReturnType<typeof vi.fn>, path: string): number {
  return fetchMock.mock.calls.filter((call) => call[0] === path).length;
}
