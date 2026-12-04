import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";

import type { TrackState } from "@/api/types";
import { FRAME_LIMIT } from "@/lib/events";
import { useTelemetry } from "@/hooks/useTelemetry";
import { StationProvider } from "@/store";
import { callsTo, fakeConnector, frame, stubSnapshot, track } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(state: TrackState, routes: Record<string, unknown>) {
  const connector = fakeConnector();
  const fetchMock = stubSnapshot({ track: { ...track(state), pass_id: 7 }, routes });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <StationProvider connect={connector.connect}>{children}</StationProvider>
  );
  return { connector, fetchMock, ...renderHook(() => useTelemetry(), { wrapper }) };
}

function live(connector: ReturnType<typeof fakeConnector>, record: ReturnType<typeof frame>) {
  act(() =>
    connector
      .options()
      .onEvent({ type: "telemetry.frame", time: "2026-12-03T12:00:00Z", data: record }),
  );
}

it("fetches the tracked pass's frames while tracking, newest first", async () => {
  const { result, fetchMock } = mount("tracking", {
    "/telemetry?limit=200&pass_id=7": [frame(2, { pass_id: 7 }), frame(1, { pass_id: 7 })],
  });
  await waitFor(() => expect(result.current.frames.map((f) => f.id)).toEqual([2, 1]));
  expect(callsTo(fetchMock, "/api/v1/telemetry?limit=200&pass_id=7")).toBe(1);
  expect(result.current.loading).toBe(false);
});

it("merges live frames of the tracked pass and drops other passes", async () => {
  const { result, connector } = mount("tracking", {
    "/telemetry?limit=200&pass_id=7": [frame(1, { pass_id: 7 })],
  });
  await waitFor(() => expect(result.current.frames).toHaveLength(1));
  live(connector, frame(2, { pass_id: 7 }));
  live(connector, frame(3, { pass_id: 8 }));
  live(connector, frame(1, { pass_id: 7 }));
  expect(result.current.frames.map((f) => f.id)).toEqual([2, 1]);
});

it("fetches the latest 50 frames when idle and merges frames of any pass", async () => {
  const { result, connector, fetchMock } = mount("idle", {
    "/telemetry?limit=50": [frame(1, { pass_id: 4 })],
  });
  await waitFor(() => expect(result.current.frames).toHaveLength(1));
  live(connector, frame(2, { pass_id: 9 }));
  expect(result.current.frames.map((f) => f.id)).toEqual([2, 1]);
  expect(callsTo(fetchMock, "/api/v1/telemetry?limit=50")).toBe(1);
});

it("refetches once when the track ends", async () => {
  const { result, connector, fetchMock } = mount("tracking", {
    "/telemetry?limit=200&pass_id=7": [],
    "/telemetry?limit=50": [frame(5, { pass_id: 7 })],
  });
  await waitFor(() => expect(result.current.loading).toBe(false));
  const ended = { ...track("done"), pass_id: 7 };
  act(() => connector.options().onEvent({ type: "track.state", time: "t", data: ended }));
  await waitFor(() => expect(result.current.frames.map((f) => f.id)).toEqual([5]));
  const idle = { ...track("idle"), pass_id: null };
  act(() => connector.options().onEvent({ type: "track.state", time: "t", data: idle }));
  expect(callsTo(fetchMock, "/api/v1/telemetry?limit=50")).toBe(1);
});

it("reports a failed fetch", async () => {
  const connector = fakeConnector();
  const fetchMock = stubSnapshot();
  const base = fetchMock.getMockImplementation() as (path: string) => Promise<Response>;
  fetchMock.mockImplementation((path: string) =>
    path.startsWith("/api/v1/telemetry")
      ? Promise.resolve(new Response(JSON.stringify({ detail: "boom" }), { status: 500 }))
      : base(path),
  );
  const wrapper = ({ children }: { children: ReactNode }) => (
    <StationProvider connect={connector.connect}>{children}</StationProvider>
  );
  const { result } = renderHook(() => useTelemetry(), { wrapper });
  await waitFor(() => expect(result.current.error).not.toBeNull());
});

function setTrack(
  connector: ReturnType<typeof fakeConnector>,
  state: TrackState,
  passId: number | null,
) {
  const data = { ...track(state), pass_id: passId };
  act(() => connector.options().onEvent({ type: "track.state", time: "t", data }));
}

it("refetches for each of two consecutive track ends with the same pass", async () => {
  const { result, connector, fetchMock } = mount("tracking", {
    "/telemetry?limit=200&pass_id=7": [],
    "/telemetry?limit=50": [],
  });
  await waitFor(() => expect(result.current.loading).toBe(false));
  setTrack(connector, "done", 7);
  setTrack(connector, "idle", null);
  setTrack(connector, "tracking", 7);
  setTrack(connector, "done", 7);
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/telemetry?limit=50")).toBe(2));
});

it("drops the old pass's frames and fetches the next pass", async () => {
  const { result, connector, fetchMock } = mount("tracking", {
    "/telemetry?limit=200&pass_id=7": [frame(1, { pass_id: 7 })],
    "/telemetry?limit=200&pass_id=8": [frame(2, { pass_id: 8 })],
  });
  await waitFor(() => expect(result.current.frames.map((f) => f.id)).toEqual([1]));
  setTrack(connector, "tracking", 8);
  await waitFor(() => expect(result.current.frames.map((f) => f.id)).toEqual([2]));
  expect(callsTo(fetchMock, "/api/v1/telemetry?limit=200&pass_id=8")).toBe(1);
});

it("fetches the latest frames when mounted after a track has ended", async () => {
  const { result } = mount("done", { "/telemetry?limit=50": [frame(1)] });
  await waitFor(() => expect(result.current.frames).toHaveLength(1));
});

it("refetches after the event socket reconnects", async () => {
  const { result, connector, fetchMock } = mount("idle", { "/telemetry?limit=50": [] });
  act(() => connector.options().onStatus("connected"));
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/telemetry?limit=50")).toBe(1));
  await waitFor(() => expect(result.current.loading).toBe(false));
  const before = 1;
  act(() => connector.options().onStatus("disconnected"));
  act(() => connector.options().onStatus("connected"));
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/telemetry?limit=50")).toBe(before + 1));
});

it("caps the merged frames at the frame limit, newest first", async () => {
  const many = Array.from({ length: FRAME_LIMIT }, (_, i) =>
    frame(FRAME_LIMIT - i, { pass_id: 7 }),
  );
  const { result, connector } = mount("tracking", { "/telemetry?limit=200&pass_id=7": many });
  await waitFor(() => expect(result.current.frames).toHaveLength(FRAME_LIMIT));
  live(connector, frame(FRAME_LIMIT + 1, { pass_id: 7 }));
  expect(result.current.frames).toHaveLength(FRAME_LIMIT);
  expect(result.current.frames[0]?.id).toBe(FRAME_LIMIT + 1);
  expect(result.current.frames.at(-1)?.id).toBe(2);
});
