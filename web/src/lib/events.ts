import type {
  DecoderOut,
  DeviceHealth,
  DeviceOut,
  ScheduledPass,
  SourceStatus,
  StationEvent,
  TelemetryRecord,
  TrackStatus,
} from "@/api/types";
import { formatUtcTime } from "@/lib/format";

export const LOG_LIMIT = 500;
export const FRAME_LIMIT = 200;

export interface StationState {
  track: TrackStatus | null;
  devices: Record<string, DeviceOut>;
  sources: Record<string, SourceStatus>;
  decoders: Record<string, DecoderOut>;
  /** Live telemetry frames, newest last. */
  frames: TelemetryRecord[];
  log: StationEvent[];
  catalogVersion: number;
  settingsVersion: number;
  scheduleVersion: number;
  connected: boolean;
  /** Times the event socket came back after a drop. */
  reconnects: number;
}

export const EMPTY_STATE: StationState = {
  track: null,
  devices: {},
  sources: {},
  decoders: {},
  frames: [],
  log: [],
  catalogVersion: 0,
  settingsVersion: 0,
  scheduleVersion: 0,
  connected: false,
  reconnects: 0,
};

type Reducer = (state: StationState, data: unknown) => StationState;

const NOT_LOGGED = new Set(["track.tick", "telemetry.frame", "pong"]);

const setTrack: Reducer = (state, data) => ({ ...state, track: data as TrackStatus });

const REDUCERS: Record<string, Reducer> = {
  "track.tick": setTrack,
  "track.state": setTrack,
  "device.health": (state, data) => {
    const { name, ...health } = data as { name: string } & DeviceHealth;
    const device = state.devices[name];
    if (device === undefined) {
      return state;
    }
    return { ...state, devices: { ...state.devices, [name]: { ...device, health } } };
  },
  "decoder.health": (state, data) => {
    const { name, ...health } = data as { name: string } & DeviceHealth;
    const decoder = state.decoders[name];
    if (decoder === undefined) {
      return state;
    }
    return { ...state, decoders: { ...state.decoders, [name]: { ...decoder, health } } };
  },
  "telemetry.frame": (state, data) => {
    const frame = data as TelemetryRecord;
    if (state.frames.some((known) => known.id === frame.id)) {
      return state;
    }
    return { ...state, frames: [...state.frames, frame].slice(-FRAME_LIMIT) };
  },
  "source.status": (state, data) => {
    const status = data as SourceStatus;
    return { ...state, sources: { ...state.sources, [status.name]: status } };
  },
  "catalog.updated": (state) => ({ ...state, catalogVersion: state.catalogVersion + 1 }),
  "settings.changed": (state) => ({ ...state, settingsVersion: state.settingsVersion + 1 }),
  "schedule.updated": (state) => ({ ...state, scheduleVersion: state.scheduleVersion + 1 }),
};

export function applyEvent(state: StationState, event: StationEvent): StationState {
  const reduce = REDUCERS[event.type];
  const next = reduce === undefined ? state : reduce(state, event.data);
  if (NOT_LOGGED.has(event.type)) {
    return next;
  }
  return { ...next, log: [...next.log, event].slice(-LOG_LIMIT) };
}

interface AlertData {
  reason: string;
  device?: string;
  rotator?: string | null;
}

const DESCRIBERS: Record<string, (data: never) => string> = {
  "track.alert": (data: AlertData) =>
    [data.reason, data.device ?? data.rotator].filter(Boolean).join(" "),
  "device.health": (data: { name: string } & DeviceHealth) =>
    `${data.name}: ${[data.state, data.message].filter(Boolean).join(" ")}`,
  "decoder.health": (data: { name: string } & DeviceHealth) =>
    `${data.name}: ${[data.state, data.message].filter(Boolean).join(" ")}`,
  "source.status": (data: SourceStatus) => `${data.name}: ${data.message}`,
  "catalog.updated": (data: { source: string; records: number }) =>
    `${data.source}: ${data.records} records`,
  "settings.changed": (data: { changed: string[] }) => `settings: ${data.changed.join(", ")}`,
  "schedule.updated": (data: { reason: string; next: ScheduledPass | null }) =>
    `Schedule updated (${data.reason})` +
    (data.next === null
      ? ""
      : `, next ${data.next.name} at ${formatUtcTime(data.next.aos).slice(0, 5)}`),
  "track.state": (data: TrackStatus) =>
    [data.name ?? "track", data.state, data.reason].filter(Boolean).join(" "),
};

export function describeEvent(event: StationEvent): string {
  const describe = DESCRIBERS[event.type] as ((data: unknown) => string) | undefined;
  return describe === undefined ? event.type : describe(event.data);
}
