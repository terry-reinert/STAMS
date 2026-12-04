import { vi } from "vitest";

import type {
  DecoderOut,
  DeviceOut,
  DeviceState,
  Settings,
  SatelliteOut,
  ScheduledPass,
  SourceStatus,
  TelemetryRecord,
  TrackState,
  Transponder,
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
      recording: false,
      modes: [],
      min_step_hz: 1,
      coverage: {},
    },
  };
}

export function decoder(
  name: string,
  state: DeviceState,
  lastValue: string | null = null,
): DecoderOut {
  return {
    config: { name, driver: "sim", enabled: true, settings: {} },
    health: { state, message: "", since: "2026-12-03T00:00:00Z", last_value: lastValue },
  };
}

export function frame(id: number, overrides: Partial<TelemetryRecord> = {}): TelemetryRecord {
  return {
    id,
    pass_id: 1,
    norad_id: 25544,
    source: "sim",
    received_at: "2026-12-03T12:15:30Z",
    raw_hex: "c0ffee",
    length: 3,
    decoded: null,
    ...overrides,
  };
}

export function rotator(name: string, state: DeviceState): DeviceOut {
  const base = device(name, state);
  return {
    ...base,
    config: { ...base.config, roles: ["rotator"] },
    capabilities: {
      az_min_deg: 0,
      az_max_deg: 450,
      el_min_deg: 0,
      el_max_deg: 180,
      resolution_deg: 1,
      has_park: true,
    },
  };
}

export function source(name: string): SourceStatus {
  return {
    name,
    last_ok: null,
    last_attempt: null,
    last_error: null,
    halted: false,
    message: "",
    interval_s: 7200,
  };
}

export function track(state: TrackState): TrackStatus {
  return {
    state,
    norad_id: null,
    name: null,
    aos: null,
    los: null,
    max_elevation_deg: null,
    rotator: null,
    path_mode: null,
    crosses_stop: false,
    commanded: null,
    readback: null,
    look: null,
    command_count: 0,
    reason: null,
    pass_id: null,
    transponder_uuid: null,
    uplink: null,
    downlink: null,
    followers: [],
    f_down_sat: null,
    f_up_sat: null,
    f_down_radio: null,
    f_up_radio: null,
    retune_count: 0,
    tuning: "full",
    cal_down_hz: null,
    cal_up_hz: null,
    origin: "manual",
  };
}

export function scheduledPass(overrides: Partial<ScheduledPass> = {}): ScheduledPass {
  return {
    norad_id: 25544,
    name: "ISS",
    aos: "2026-12-03T12:10:00Z",
    aos_azimuth_deg: 200,
    max_time: "2026-12-03T12:15:00Z",
    max_elevation_deg: 61,
    max_azimuth_deg: 90,
    los: "2026-12-03T12:29:00Z",
    los_azimuth_deg: 10,
    duration_s: 19 * 60,
    stale: false,
    trackable: true,
    transponder_uuid: null,
    status: "candidate",
    reason: null,
    priority: 0,
    min_elevation_deg: 10,
    ...overrides,
  };
}

export function settings(locationName: string | null): Settings {
  const location =
    locationName === null
      ? null
      : { name: locationName, latitude: 0, longitude: 0, elevation_m: 0 };
  return {
    location,
    devices: [],
    roles: { preference: {} },
    sources: [],
    decoders: [],
    scheduler: { auto: false, horizon_hours: 48, lead_seconds: 120, park_at_los: true },
    doppler: { tuning: "full", master_dial: "downlink" },
    server: { bind: "127.0.0.1:8080", allowed_hosts: [] },
    ptt_policy: "never",
    tick_rate_hz: 2,
  } as unknown as Settings;
}

export interface Snapshot {
  track?: TrackStatus;
  devices?: DeviceOut[];
  sources?: SourceStatus[];
  decoders?: DecoderOut[];
  settings?: Settings;
  /** Extra GET bodies keyed by full path under `/api/v1`; a path without its query is the fallback. */
  routes?: Record<string, unknown>;
  /** POST, PATCH, PUT, and DELETE replies keyed by path; unlisted ones answer 204. */
  posts?: Record<string, { status: number; body: unknown }>;
}

function respond(status: number, body: unknown): Promise<Response> {
  return Promise.resolve(
    new Response(body === undefined ? null : JSON.stringify(body), { status }),
  );
}

function getRoutes(snapshot: Snapshot): Record<string, unknown> {
  const routes: Record<string, unknown> = {
    "/api/v1/track": snapshot.track ?? track("idle"),
    "/api/v1/devices": snapshot.devices ?? [],
    "/api/v1/sources": snapshot.sources ?? [],
    "/api/v1/decoders": snapshot.decoders ?? [],
    "/api/v1/schema/decoders": {},
    "/api/v1/settings": snapshot.settings ?? settings(null),
  };
  for (const [path, body] of Object.entries(snapshot.routes ?? {})) {
    routes[`/api/v1${path}`] = body;
  }
  return routes;
}

function lookup(routes: Record<string, unknown>, path: string): unknown {
  return path in routes ? routes[path] : routes[path.split("?")[0] ?? path];
}

const MUTATIONS = new Set(["POST", "PATCH", "PUT", "DELETE"]);

export function stubSnapshot(snapshot: Snapshot = {}): ReturnType<typeof vi.fn> {
  const routes = getRoutes(snapshot);
  const posts = snapshot.posts ?? {};
  const fetchMock = vi.fn((path: string, init?: RequestInit) => {
    if (MUTATIONS.has(init?.method ?? "GET")) {
      const reply = posts[path.replace("/api/v1", "")];
      return reply === undefined ? respond(204, undefined) : respond(reply.status, reply.body);
    }
    const body = lookup(routes, path);
    return body === undefined ? respond(404, {}) : respond(200, body);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

/** Hold every request of one method until the returned function is called. */
export function holdRequests(fetchMock: ReturnType<typeof vi.fn>, method: string): () => void {
  const reply = fetchMock.getMockImplementation() as (path: string, init?: RequestInit) => unknown;
  const releases: Array<() => void> = [];
  const gate = new Promise<void>((resolve) => releases.push(resolve));
  fetchMock.mockImplementation((path: string, init?: RequestInit) =>
    init?.method === method ? gate.then(() => reply(path, init)) : reply(path, init),
  );
  return () => releases.forEach((release) => release());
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

function bodiesSent(fetchMock: ReturnType<typeof vi.fn>, method: string, path: string): unknown[] {
  return fetchMock.mock.calls
    .filter((call) => call[0] === path && (call[1] as RequestInit | undefined)?.method === method)
    .map((call) => JSON.parse(String((call[1] as RequestInit).body)));
}

export function bodiesPosted(fetchMock: ReturnType<typeof vi.fn>, path: string): unknown[] {
  return bodiesSent(fetchMock, "POST", path);
}

export function bodiesPatched(fetchMock: ReturnType<typeof vi.fn>, path: string): unknown[] {
  return bodiesSent(fetchMock, "PATCH", path);
}

export function bodiesPut(fetchMock: ReturnType<typeof vi.fn>, path: string): unknown[] {
  return bodiesSent(fetchMock, "PUT", path);
}

/** Count requests of one method to a path, for calls that carry no body. */
export function requestsWith(
  fetchMock: ReturnType<typeof vi.fn>,
  method: string,
  path: string,
): number {
  return fetchMock.mock.calls.filter(
    (call) => call[0] === path && (call[1] as RequestInit | undefined)?.method === method,
  ).length;
}

export function transponder(uuid: string, description: string): Transponder {
  return {
    uuid,
    norad_id: 25544,
    description,
    kind: "transmitter",
    uplink_low_hz: null,
    uplink_high_hz: null,
    downlink_low_hz: 145_800_000,
    downlink_high_hz: 145_800_000,
    uplink_mode: null,
    downlink_mode: "fm",
    inverting: false,
    baud: null,
    subtone_hz: null,
    callsign: null,
    status: "active",
    source: "satnogs",
  };
}

export function satellite(noradId: number, name: string): SatelliteOut {
  return {
    norad_id: noradId,
    name,
    enabled: false,
    trackable: true,
    epoch: "2026-12-03T00:00:00Z",
    transponders: [],
    config: {
      norad_id: noradId,
      enabled: false,
      priority: 0,
      min_elevation_deg: 10,
      default_transponder: null,
      transponders: [],
      cal_down_hz: 0,
      cal_up_hz: 0,
      device_overrides: {},
    },
  };
}
