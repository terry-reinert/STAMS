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
import type {
  DecoderOut,
  DeviceOut,
  Settings,
  SourceStatus,
  StationEvent,
  TelemetryRecord,
  TrackStatus,
} from "@/api/types";
import { EMPTY_STATE, applyEvent } from "@/lib/events";
import type { StationState } from "@/lib/events";
import { reportError } from "@/lib/toast";
import { connectEvents, eventsUrl } from "@/lib/ws";

type Action =
  | { type: "event"; event: StationEvent }
  | { type: "snapshot"; snapshot: Snapshot }
  | { type: "track"; track: TrackStatus }
  | { type: "connected"; connected: boolean }
  | { type: "reconnected" };

interface Snapshot {
  track: TrackStatus;
  devices: DeviceOut[];
  sources: SourceStatus[];
  decoders: DecoderOut[];
  /** Events that arrived while the snapshot was requested, replayed onto it. */
  events: StationEvent[];
}

function keyed<T>(items: T[], key: (item: T) => string): Record<string, T> {
  return Object.fromEntries(items.map((item) => [key(item), item]));
}

const byDeviceName = (device: DeviceOut | DecoderOut): string => device.config.name;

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
    decoders: keyed(snapshot.decoders, byDeviceName),
  };
  const replayed = snapshot.events.reduce(applyEvent, fresh);
  return {
    ...replayed,
    log: state.log,
    catalogVersion: state.catalogVersion,
    settingsVersion: state.settingsVersion,
    scheduleVersion: state.scheduleVersion,
  };
}

function reduce(state: StationState, action: Action): StationState {
  switch (action.type) {
    case "event":
      return applyEvent(state, action.event);
    case "snapshot":
      return applySnapshot(state, action.snapshot);
    case "track":
      return { ...state, track: action.track };
    case "connected":
      return { ...state, connected: action.connected };
    case "reconnected":
      return { ...state, reconnects: state.reconnects + 1 };
  }
}

/**
 * The station state without the track and the frames, which change often and have `useTrack`
 * and `useFrames`.
 */
export type StationView = Omit<StationState, "track" | "frames">;

interface StationContext {
  state: StationView;
  /** False until the first snapshot lands or the event socket reports it is down. */
  settled: boolean;
  settings: Settings | null;
  refresh: () => Promise<void>;
  /** Replace the track status with an API reply that no event announces. */
  setTrack: (track: TrackStatus) => void;
  reloadSettings: () => Promise<void>;
}

const Context = createContext<StationContext | null>(null);
const TrackContext = createContext<TrackStatus | null | undefined>(undefined);
const FramesContext = createContext<TelemetryRecord[] | undefined>(undefined);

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

/** The live telemetry frames, newest last. */
export function useFrames(): TelemetryRecord[] {
  const value = use(FramesContext);
  if (value === undefined) {
    throw new Error("useFrames must be used inside a StationProvider");
  }
  return value;
}

/** The state without the track and frames, memoized so a track tick leaves it as it was. */
function useStationView(state: StationState): StationView {
  const {
    devices,
    sources,
    decoders,
    log,
    catalogVersion,
    settingsVersion,
    scheduleVersion,
    connected,
    reconnects,
  } = state;
  return useMemo(
    () => ({
      devices,
      sources,
      decoders,
      log,
      catalogVersion,
      settingsVersion,
      scheduleVersion,
      connected,
      reconnects,
    }),
    [
      devices,
      sources,
      decoders,
      log,
      catalogVersion,
      settingsVersion,
      scheduleVersion,
      connected,
      reconnects,
    ],
  );
}

interface ProviderProps {
  children: ReactNode;
  connect?: typeof connectEvents;
}

export function StationProvider({ children, connect = connectEvents }: ProviderProps) {
  const [state, dispatch] = useReducer(reduce, EMPTY_STATE);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [settled, setSettled] = useState(false);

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
      const [track, devices, sources, decoders] = await Promise.all([
        get<TrackStatus>("/track"),
        get<DeviceOut[]>("/devices"),
        get<SourceStatus[]>("/sources"),
        get<DecoderOut[]>("/decoders"),
        reloadSettings(),
      ]);
      dispatch({ type: "snapshot", snapshot: { track, devices, sources, decoders, events } });
      setSettled(true);
    } finally {
      buffered.current = null;
    }
  }, [reloadSettings]);

  /**
   * Request a snapshot unless one is in flight.
   *
   * During a flight, `rerun` asks for one more request after it lands, for callers that need
   * state newer than their own change; otherwise the caller shares the flight. A failed
   * request is reported once, here, and the returned promise always resolves.
   */
  const loadSnapshot = useCallback(
    (rerun: boolean): Promise<void> => {
      if (inFlight.current !== null) {
        again.current ||= rerun;
        return inFlight.current;
      }
      const run = async (): Promise<void> => {
        again.current = false;
        try {
          await fetchSnapshot();
        } catch (error) {
          reportError(error);
        }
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
            if (reconnected.current) {
              dispatch({ type: "reconnected" });
            }
            void loadRef.current(reconnected.current);
            reconnected.current = true;
          } else {
            setSettled(true);
          }
        },
      }),
    [connect],
  );

  useEffect(() => {
    void loadRef.current(false);
  }, []);

  useEffect(() => {
    if (state.settingsVersion !== 0) {
      void loadRef.current(true);
    }
  }, [state.settingsVersion]);

  const view = useStationView(state);
  const value = useMemo(
    () => ({ state: view, settled, settings, refresh, setTrack, reloadSettings }),
    [view, settled, settings, refresh, setTrack, reloadSettings],
  );

  return (
    <Context value={value}>
      <TrackContext value={state.track}>
        <FramesContext value={state.frames}>{children}</FramesContext>
      </TrackContext>
    </Context>
  );
}
