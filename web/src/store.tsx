import {
  createContext,
  use,
  useCallback,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from "react";
import type { ReactNode } from "react";

import { get } from "@/api/client";
import type { DeviceOut, Settings, SourceStatus, StationEvent, TrackStatus } from "@/api/types";
import { EMPTY_STATE, applyEvent } from "@/lib/events";
import type { StationState } from "@/lib/events";
import { reportError } from "@/lib/toast";
import { connectEvents, eventsUrl } from "@/lib/ws";

type Action =
  | { type: "event"; event: StationEvent }
  | { type: "snapshot"; snapshot: Snapshot }
  | { type: "devices"; devices: DeviceOut[] }
  | { type: "track"; track: TrackStatus }
  | { type: "connected"; connected: boolean };

interface Snapshot {
  track: TrackStatus;
  devices: DeviceOut[];
  sources: SourceStatus[];
  /** Events that arrived while the snapshot was requested, replayed onto it. */
  events: StationEvent[];
}

function keyed<T>(items: T[], key: (item: T) => string): Record<string, T> {
  return Object.fromEntries(items.map((item) => [key(item), item]));
}

const byDeviceName = (device: DeviceOut): string => device.config.name;

/**
 * Replace the snapshot's parts of the state and replay the events that arrived meanwhile.
 *
 * Those events already reached the log and the version counters, so both are kept as they are.
 */
function applySnapshot(state: StationState, snapshot: Snapshot): StationState {
  const fresh: StationState = {
    ...state,
    track: snapshot.track,
    devices: keyed(snapshot.devices, byDeviceName),
    sources: keyed(snapshot.sources, (source) => source.name),
  };
  const replayed = snapshot.events.reduce(applyEvent, fresh);
  return {
    ...replayed,
    log: state.log,
    catalogVersion: state.catalogVersion,
    settingsVersion: state.settingsVersion,
  };
}

function reduce(state: StationState, action: Action): StationState {
  switch (action.type) {
    case "event":
      return applyEvent(state, action.event);
    case "snapshot":
      return applySnapshot(state, action.snapshot);
    case "devices":
      return { ...state, devices: keyed(action.devices, byDeviceName) };
    case "track":
      return { ...state, track: action.track };
    case "connected":
      return { ...state, connected: action.connected };
  }
}

/** The station state without the track, which changes on every tick and has `useTrack`. */
export type StationView = Omit<StationState, "track">;

interface StationContext {
  state: StationView;
  settings: Settings | null;
  refresh: () => Promise<void>;
  /** Replace the track status with an API reply that no event announces. */
  setTrack: (track: TrackStatus) => void;
  reloadSettings: () => Promise<void>;
}

const Context = createContext<StationContext | null>(null);
const TrackContext = createContext<TrackStatus | null | undefined>(undefined);

export function useStation(): StationContext {
  const value = use(Context);
  if (value === null) {
    throw new Error("useStation must be used inside a StationProvider");
  }
  return value;
}

/** The running track's status, or null before the first snapshot lands. */
export function useTrack(): TrackStatus | null {
  const value = use(TrackContext);
  if (value === undefined) {
    throw new Error("useTrack must be used inside a StationProvider");
  }
  return value;
}

interface ProviderProps {
  children: ReactNode;
  connect?: typeof connectEvents;
}

export function StationProvider({ children, connect = connectEvents }: ProviderProps) {
  const [state, dispatch] = useReducer(reduce, EMPTY_STATE);
  const [settings, setSettings] = useState<Settings | null>(null);

  const reloadSettings = useCallback(async () => {
    setSettings(await get<Settings>("/settings"));
  }, []);

  const buffered = useRef<StationEvent[] | null>(null);
  const inFlight = useRef<Promise<void> | null>(null);
  const again = useRef(false);

  const fetchSnapshot = useCallback(async () => {
    const events: StationEvent[] = [];
    buffered.current = events;
    try {
      const [track, devices, sources] = await Promise.all([
        get<TrackStatus>("/track"),
        get<DeviceOut[]>("/devices"),
        get<SourceStatus[]>("/sources"),
        reloadSettings(),
      ]);
      dispatch({ type: "snapshot", snapshot: { track, devices, sources, events } });
    } finally {
      buffered.current = null;
    }
  }, [reloadSettings]);

  /**
   * Request a snapshot unless one is in flight.
   *
   * During a flight, `rerun` asks for one more request after it lands, for callers that need
   * state newer than their own change; otherwise the caller shares the flight.
   */
  const loadSnapshot = useCallback(
    (rerun: boolean): Promise<void> => {
      if (inFlight.current !== null) {
        again.current ||= rerun;
        return inFlight.current;
      }
      const run = async (): Promise<void> => {
        again.current = false;
        await fetchSnapshot();
        if (again.current) {
          await run();
        }
      };
      inFlight.current = run().finally(() => {
        inFlight.current = null;
      });
      return inFlight.current;
    },
    [fetchSnapshot],
  );

  const refresh = useCallback(() => loadSnapshot(true), [loadSnapshot]);

  const setTrack = useCallback((track: TrackStatus) => dispatch({ type: "track", track }), []);

  const reconnected = useRef(false);
  const loadRef = useRef(loadSnapshot);
  loadRef.current = loadSnapshot;

  useEffect(
    () =>
      connect({
        url: eventsUrl(window.location),
        onEvent: (event) => {
          buffered.current?.push(event);
          dispatch({ type: "event", event });
        },
        onStatus: (status) => {
          dispatch({ type: "connected", connected: status === "connected" });
          if (status === "connected") {
            loadRef.current(reconnected.current).catch(reportError);
            reconnected.current = true;
          }
        },
      }),
    [connect],
  );

  useEffect(() => {
    loadRef.current(false).catch(reportError);
  }, []);

  useEffect(() => {
    if (state.settingsVersion === 0) {
      return;
    }
    Promise.all([
      reloadSettings(),
      get<DeviceOut[]>("/devices").then((devices) => dispatch({ type: "devices", devices })),
    ]).catch(reportError);
  }, [state.settingsVersion, reloadSettings]);

  const { track, devices, sources, log, catalogVersion, settingsVersion, connected } = state;
  const view = useMemo(
    () => ({ devices, sources, log, catalogVersion, settingsVersion, connected }),
    [devices, sources, log, catalogVersion, settingsVersion, connected],
  );
  const value = useMemo(
    () => ({ state: view, settings, refresh, setTrack, reloadSettings }),
    [view, settings, refresh, setTrack, reloadSettings],
  );

  return (
    <Context value={value}>
      <TrackContext value={track}>{children}</TrackContext>
    </Context>
  );
}
