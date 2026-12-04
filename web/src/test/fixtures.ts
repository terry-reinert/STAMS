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
  /** Extra GET bodies keyed by full path under `/api/v1`; a path without its query is the fallback. */
  routes?: Record<string, unknown>;
  /** POST replies keyed by path; unlisted POSTs answer 204. */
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

export function stubSnapshot(snapshot: Snapshot = {}): ReturnType<typeof vi.fn> {
  const routes = getRoutes(snapshot);
  const posts = snapshot.posts ?? {};
  const fetchMock = vi.fn((path: string, init?: RequestInit) => {
    if (init?.method === "POST" || init?.method === "DELETE") {
      const reply = posts[path.replace("/api/v1", "")];
      return reply === undefined ? respond(204, undefined) : respond(reply.status, reply.body);
    }
    const body = lookup(routes, path);
    return body === undefined ? respond(404, {}) : respond(200, body);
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

export function bodiesPosted(fetchMock: ReturnType<typeof vi.fn>, path: string): unknown[] {
  return fetchMock.mock.calls
    .filter((call) => call[0] === path && (call[1] as RequestInit | undefined)?.method === "POST")
    .map((call) => JSON.parse(String((call[1] as RequestInit).body)));
}
