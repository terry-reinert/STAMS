import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { useSchedule } from "@/hooks/useSchedule";
import { StationProvider } from "@/store";
import { callsTo, fakeConnector, scheduledPass, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const candidate = scheduledPass({ aos: "2026-12-03T11:00:00Z" });
const queued = scheduledPass({ norad_id: 43770, name: "AO-91", status: "queued" });
const forced = scheduledPass({ norad_id: 7530, name: "AO-7", status: "forced" });

function mount(connector = fakeConnector()) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <StationProvider connect={connector.connect}>{children}</StationProvider>
  );
  return { connector, ...renderHook(() => useSchedule(), { wrapper }) };
}

it("fetches the schedule once and exposes rows, a row lookup, and the next pass", async () => {
  const fetchMock = stubSnapshot({ routes: { "/schedule": [candidate, queued, forced] } });
  const { result } = mount();
  await waitFor(() => expect(result.current.rows).toHaveLength(3));
  expect(result.current.rowFor(queued)).toEqual(queued);
  expect(result.current.next).toEqual(queued);
  expect(result.current.loading).toBe(false);
  expect(result.current.error).toBeNull();
  expect(callsTo(fetchMock, "/api/v1/schedule")).toBe(1);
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

it("refetches when a schedule.updated event arrives", async () => {
  const fetchMock = stubSnapshot({ routes: { "/schedule": [candidate] } });
  const { result, connector } = mount();
  await waitFor(() => expect(result.current.loading).toBe(false));
  const before = callsTo(fetchMock, "/api/v1/schedule");
  act(() =>
    connector.options().onEvent({
      type: "schedule.updated",
      time: "2026-12-03T10:00:00Z",
      data: { reason: "auto", next: null, count: 1 },
    }),
  );
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/schedule")).toBe(before + 1));
});

it("refetches when the catalog or settings change", async () => {
  const fetchMock = stubSnapshot({ routes: { "/schedule": [candidate] } });
  const { result, connector } = mount();
  await waitFor(() => expect(result.current.loading).toBe(false));
  const before = callsTo(fetchMock, "/api/v1/schedule");
  act(() =>
    connector.options().onEvent({
      type: "catalog.updated",
      time: "2026-12-03T10:00:00Z",
      data: { source: "a", records: 1 },
    }),
  );
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/schedule")).toBe(before + 1));
  act(() =>
    connector.options().onEvent({
      type: "settings.changed",
      time: "2026-12-03T10:00:01Z",
      data: { changed: ["scheduler"] },
    }),
  );
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/schedule")).toBeGreaterThan(before + 1));
});

it("reports a failed request", async () => {
  stubSnapshot();
  const { result } = mount();
  await waitFor(() => expect(result.current.error).not.toBeNull());
  expect(result.current.rows).toEqual([]);
  expect(result.current.next).toBeNull();
});
