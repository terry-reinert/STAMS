import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";

import type { StationEvent } from "@/api/types";
import { StationProvider, useSchedule, useStation } from "@/store";
import {
  callsTo,
  fakeConnector,
  scheduledPass,
  stubSnapshot,
  type FakeConnector,
} from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const SCHEDULE = "/api/v1/schedule";
const HOUR = 3600_000;

/** An ISO instant `ms` milliseconds from now. */
const fromNow = (ms: number): string => new Date(Date.now() + ms).toISOString();

const candidate = scheduledPass({ aos: fromNow(HOUR) });
const queued = scheduledPass({
  norad_id: 43770,
  name: "AO-91",
  status: "queued",
  aos: fromNow(2 * HOUR),
});
const forced = scheduledPass({
  norad_id: 7530,
  name: "AO-7",
  status: "forced",
  aos: fromNow(3 * HOUR),
});

function event(type: string, data: unknown): StationEvent {
  return { type, time: "2026-12-03T10:00:00Z", data };
}

const scheduleUpdated = event("schedule.updated", { reason: "catalog", next: null, count: 1 });

function mount(connector = fakeConnector()) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <StationProvider connect={connector.connect}>{children}</StationProvider>
  );
  return { connector, ...renderHook(() => useSchedule(), { wrapper }) };
}

function NextLine({ id }: { id: string }) {
  const { next, loading } = useSchedule();
  return <span data-testid={id}>{loading ? "loading" : (next?.name ?? "none")}</span>;
}

/** Mount two schedule consumers, as the dashboard and the station panel are. */
function mountTwo(connector: FakeConnector = fakeConnector()): FakeConnector {
  render(
    <StationProvider connect={connector.connect}>
      <NextLine id="a" />
      <NextLine id="b" />
    </StationProvider>,
  );
  return connector;
}

/** Let every pending request and the renders it causes finish. */
async function settle(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20));
  });
}

it("fetches the schedule once and exposes rows, a row lookup, and the next pass", async () => {
  const fetchMock = stubSnapshot({ routes: { "/schedule": [candidate, queued, forced] } });
  const { result } = mount();
  await waitFor(() => expect(result.current.rows).toHaveLength(3));
  expect(result.current.rowFor(queued)).toEqual(queued);
  expect(result.current.next).toEqual(queued);
  expect(result.current.loading).toBe(false);
  expect(result.current.error).toBeNull();
  expect(callsTo(fetchMock, SCHEDULE)).toBe(1);
});

it("finds a row whose AOS differs from the pass by a few hundred milliseconds", async () => {
  const drifted = scheduledPass({ status: "queued", aos: "2026-12-03T12:10:00.316Z" });
  stubSnapshot({ routes: { "/schedule": [drifted] } });
  const { result } = mount();
  await waitFor(() => expect(result.current.rows).toHaveLength(1));
  expect(result.current.rowFor({ norad_id: 25544, aos: "2026-12-03T12:10:00Z" })).toEqual(drifted);
  expect(result.current.rowFor({ norad_id: 25544, aos: "2026-12-03T12:09:59.7Z" })).toEqual(
    drifted,
  );
  expect(result.current.rowFor({ norad_id: 25544, aos: "2026-12-03T12:10:01.5Z" })).toBeUndefined();
  expect(result.current.rowFor({ norad_id: 43770, aos: "2026-12-03T12:10:00Z" })).toBeUndefined();
});

it("has no next pass when nothing is queued or forced", async () => {
  stubSnapshot({ routes: { "/schedule": [candidate] } });
  const { result } = mount();
  await waitFor(() => expect(result.current.rows).toHaveLength(1));
  expect(result.current.next).toBeNull();
});

it("never names a queued pass whose AOS has passed", async () => {
  const waiting = scheduledPass({ status: "queued", aos: fromNow(-10 * 60_000) });
  stubSnapshot({ routes: { "/schedule": [waiting, queued] } });
  const { result } = mount();
  await waitFor(() => expect(result.current.rows).toHaveLength(2));
  expect(result.current.next).toEqual(queued);
});

it("moves to the following pass once the next pass's AOS goes by", async () => {
  const soon = scheduledPass({ status: "queued", aos: fromNow(300) });
  stubSnapshot({ routes: { "/schedule": [soon, queued] } });
  const { result } = mount();
  await waitFor(() => expect(result.current.next).toEqual(soon));
  await waitFor(() => expect(result.current.next).toEqual(queued));
});

it("arms the timer again when it fires before the next pass's AOS", async () => {
  let clock = Date.now();
  vi.spyOn(Date, "now").mockImplementation(() => clock);
  const soon = scheduledPass({ status: "queued", aos: new Date(clock + 100).toISOString() });
  stubSnapshot({ routes: { "/schedule": [soon, queued] } });
  const { result } = mount();
  await waitFor(() => expect(result.current.next).toEqual(soon));
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 250));
  });
  expect(result.current.next).toEqual(soon);
  clock += 200;
  await waitFor(() => expect(result.current.next).toEqual(queued));
});

it("fetches once per schedule.updated event with two consumers mounted", async () => {
  const fetchMock = stubSnapshot({ routes: { "/schedule": [queued] } });
  const connector = mountTwo();
  await waitFor(() => expect(screen.getByTestId("b")).toHaveTextContent("AO-91"));
  await settle();
  expect(callsTo(fetchMock, SCHEDULE)).toBe(1);
  act(() => connector.options().onEvent(scheduleUpdated));
  await settle();
  expect(callsTo(fetchMock, SCHEDULE)).toBe(2);
  expect(screen.getByTestId("a")).toHaveTextContent("AO-91");
});

it("waits for the scheduler's update after a catalog or settings change", async () => {
  const fetchMock = stubSnapshot({ routes: { "/schedule": [queued] } });
  const connector = mountTwo();
  await waitFor(() => expect(screen.getByTestId("a")).toHaveTextContent("AO-91"));
  await settle();
  act(() => connector.options().onEvent(event("catalog.updated", { source: "a", records: 1 })));
  act(() => connector.options().onEvent(event("settings.changed", { changed: ["scheduler"] })));
  await settle();
  expect(callsTo(fetchMock, SCHEDULE)).toBe(1);
  act(() => connector.options().onEvent(scheduleUpdated));
  await settle();
  expect(callsTo(fetchMock, SCHEDULE)).toBe(2);
});

it("refetches after the event socket reconnects", async () => {
  const fetchMock = stubSnapshot({ routes: { "/schedule": [queued] } });
  const connector = mountTwo();
  act(() => connector.options().onStatus("connected"));
  await waitFor(() => expect(screen.getByTestId("a")).toHaveTextContent("AO-91"));
  await settle();
  expect(callsTo(fetchMock, SCHEDULE)).toBe(1);
  act(() => connector.options().onStatus("disconnected"));
  act(() => connector.options().onStatus("connected"));
  await settle();
  expect(callsTo(fetchMock, SCHEDULE)).toBe(2);
});

it("does not re-render station consumers when the table lands", async () => {
  const fetchMock = stubSnapshot({ routes: { "/schedule": [queued] } });
  const replies: Array<() => void> = [];
  const reply = fetchMock.getMockImplementation() as (path: string) => Promise<Response>;
  fetchMock.mockImplementation((path: string) =>
    path === SCHEDULE
      ? new Promise<Response>((resolve) => replies.push(() => resolve(reply(path))))
      : reply(path),
  );
  let stationRenders = 0;
  function StationOnly() {
    useStation();
    stationRenders += 1;
    return null;
  }
  render(
    <StationProvider connect={fakeConnector().connect}>
      <StationOnly />
      <NextLine id="a" />
    </StationProvider>,
  );
  await settle();
  const before = stationRenders;
  await act(async () => replies.forEach((release) => release()));
  await waitFor(() => expect(screen.getByTestId("a")).toHaveTextContent("AO-91"));
  expect(stationRenders).toBe(before);
});

it("reports a failed request", async () => {
  stubSnapshot();
  const { result } = mount();
  await waitFor(() => expect(result.current.error).not.toBeNull());
  expect(result.current.rows).toEqual([]);
  expect(result.current.next).toBeNull();
});
