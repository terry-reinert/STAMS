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
  ScheduledPass,
  Settings,
  SourceStatus,
  StationEvent,
  TelemetryRecord,
  TrackStatus,
} from "@/api/types";
import { EMPTY_STATE, applyEvent } from "@/lib/events";
import type { StationState } from "@/lib/events";
import { samePass, type PassLike } from "@/lib/passes";
import { nextPass } from "@/lib/schedule";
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
 * and `useFrames`. The scheduler's table has `useSchedule`.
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
const ScheduleContext = createContext<Schedule | undefined>(undefined);

export interface Schedule {
  rows: ScheduledPass[];
  /** The row for a pass, matched by satellite and an AOS within the server's tolerance. */
  rowFor: (pass: PassLike) => ScheduledPass | undefined;
  /** The pass the scheduler will track next: the first queued or forced row still ahead. */
  next: ScheduledPass | null;
  loading: boolean;
  error: string | null;
}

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

/** The scheduler's table, fetched once per `schedule.updated` event for every consumer. */
export function useSchedule(): Schedule {
  const value = use(ScheduleContext);
  if (value === undefined) {
    throw new Error("useSchedule must be used inside a StationProvider");
  }
  return value;
}

/**
 * Fetch the scheduler's table on mount, on each `schedule.updated` event, and after the event
 * socket reconnects.
 *
 * A catalog or settings change is not a trigger: the scheduler predicts again and publishes
 * `schedule.updated` once it has, so fetching on the change itself would get the old table.
 * `next` moves on when its AOS goes by, without waiting for another event.
 */
function useScheduleTable(scheduleVersion: number, reconnects: number): Schedule {
  const [rows, setRows] = useState<ScheduledPass[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now);

  // The version and reconnect counters are triggers, not inputs.
  useEffect(() => {
    let current = true;
    get<ScheduledPass[]>("/schedule")
      .then((fetched) => {
        if (current) {
          setRows(fetched);
          setNow(Date.now());
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (current) {
          setError(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (current) {
          setLoading(false);
        }
      });
    return () => {
      current = false;
    };
  }, [scheduleVersion, reconnects]);

  const next = useMemo(() => nextPass(rows, now), [rows, now]);
  useEffect(() => {
    if (next === null) {
      return;
    }
    const aos = Date.parse(next.aos);
    let timer: ReturnType<typeof setTimeout> | undefined;
    // A timer can fire before the AOS, early or after the clock steps back; it arms again then.
    const arm = () => {
      timer = setTimeout(
        () => (Date.now() > aos ? setNow(Date.now()) : arm()),
        Math.max(aos - Date.now(), 0) + 1,
      );
    };
    arm();
    return () => clearTimeout(timer);
  }, [next]);

  return useMemo(
    () => ({
      rows,
      rowFor: (pass: PassLike) => rows.find((row) => samePass(row, pass)),
      next,
      loading,
      error,
    }),
    [rows, next, loading, error],
  );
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

/** The contexts whose values change without the station view changing. */
function LiveContexts({ state, children }: { state: StationState; children: ReactNode }) {
  const schedule = useScheduleTable(state.scheduleVersion, state.reconnects);
  return (
    <TrackContext value={state.track}>
      <FramesContext value={state.frames}>
        <ScheduleContext value={schedule}>{children}</ScheduleContext>
      </FramesContext>
    </TrackContext>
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
      <LiveContexts state={state}>{children}</LiveContexts>
    </Context>
  );
}
