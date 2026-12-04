import { createContext, use, useCallback, useEffect, useReducer, useRef, useState } from "react";
import type { ReactNode } from "react";

import { get } from "@/api/client";
import type { DeviceOut, Settings, SourceStatus, StationEvent, TrackStatus } from "@/api/types";
import { EMPTY_STATE, applyEvent } from "@/lib/events";
import type { StationState } from "@/lib/events";
import { reportError } from "@/lib/toast";
import { connectEvents, eventsUrl } from "@/lib/ws";

type Action =
  | { type: "event"; event: StationEvent }
  | { type: "snapshot"; track: TrackStatus; devices: DeviceOut[]; sources: SourceStatus[] }
  | { type: "devices"; devices: DeviceOut[] }
  | { type: "track"; track: TrackStatus }
  | { type: "connected"; connected: boolean };

function keyed<T>(items: T[], key: (item: T) => string): Record<string, T> {
  return Object.fromEntries(items.map((item) => [key(item), item]));
}

const byDeviceName = (device: DeviceOut): string => device.config.name;

function reduce(state: StationState, action: Action): StationState {
  switch (action.type) {
    case "event":
      return applyEvent(state, action.event);
    case "snapshot":
      return {
        ...state,
        track: action.track,
        devices: keyed(action.devices, byDeviceName),
        sources: keyed(action.sources, (source) => source.name),
      };
    case "devices":
      return { ...state, devices: keyed(action.devices, byDeviceName) };
    case "track":
      return { ...state, track: action.track };
    case "connected":
      return { ...state, connected: action.connected };
  }
}

interface StationContext {
  state: StationState;
  /** False until the first snapshot lands or the event socket reports it is down. */
  settled: boolean;
  settings: Settings | null;
  refresh: () => Promise<void>;
  /** Replace the track status with an API reply that no event announces. */
  setTrack: (track: TrackStatus) => void;
  reloadSettings: () => Promise<void>;
}

const Context = createContext<StationContext | null>(null);

export function useStation(): StationContext {
  const value = use(Context);
  if (value === null) {
    throw new Error("useStation must be used inside a StationProvider");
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
  const [settled, setSettled] = useState(false);

  const reloadSettings = useCallback(async () => {
    setSettings(await get<Settings>("/settings"));
  }, []);

  const refresh = useCallback(async () => {
    const [track, devices, sources] = await Promise.all([
      get<TrackStatus>("/track"),
      get<DeviceOut[]>("/devices"),
      get<SourceStatus[]>("/sources"),
      reloadSettings(),
    ]);
    dispatch({ type: "snapshot", track, devices, sources });
    setSettled(true);
  }, [reloadSettings]);

  const setTrack = useCallback((track: TrackStatus) => dispatch({ type: "track", track }), []);

  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;

  useEffect(
    () =>
      connect({
        url: eventsUrl(window.location),
        onEvent: (event) => dispatch({ type: "event", event }),
        onStatus: (status) => {
          dispatch({ type: "connected", connected: status === "connected" });
          if (status === "connected") {
            refreshRef.current().catch(reportError);
          } else {
            setSettled(true);
          }
        },
      }),
    [connect],
  );

  useEffect(() => {
    refreshRef.current().catch(reportError);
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

  return (
    <Context value={{ state, settled, settings, refresh, setTrack, reloadSettings }}>
      {children}
    </Context>
  );
}
