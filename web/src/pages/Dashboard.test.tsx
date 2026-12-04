import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { Pass } from "@/api/types";
import { Dashboard } from "@/pages/Dashboard";
import { StationProvider } from "@/store";
import {
  bodiesPosted,
  callsTo,
  fakeConnector,
  scheduledPass,
  stubSnapshot,
  track,
  type Snapshot,
} from "@/test/fixtures";

function pass(norad: number, name: string, aos: string, los: string): Pass {
  return {
    norad_id: norad,
    name,
    aos,
    los,
    max_time: aos,
    duration_s: 600,
    max_elevation_deg: 50,
    aos_azimuth_deg: 0,
    los_azimuth_deg: 0,
    stale: false,
    trackable: true,
    transponder_uuid: null,
  } as Pass;
}

const FUTURE = new Date(Date.now() + 3600_000);
const iso = (offsetMs: number): string => new Date(FUTURE.getTime() + offsetMs).toISOString();
const iss = pass(25544, "ISS", iso(0), iso(600_000));
const ao91 = pass(43770, "AO-91", iso(1200_000), iso(1800_000));

beforeEach(() => localStorage.clear());
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function mount(snapshot: Snapshot = {}) {
  const fetchMock = stubSnapshot({
    routes: {
      "/passes?hours=24&min_elevation=10": [iss, ao91],
      "/satellites?enabled_only=true": [],
    },
    ...snapshot,
  });
  const connector = fakeConnector();
  render(
    <StationProvider connect={connector.connect}>
      <Dashboard />
    </StationProvider>,
  );
  return { fetchMock, connector };
}

it("selects the first pass by default and follows a click", async () => {
  mount();
  const rows = await screen.findAllByRole("option");
  expect(rows[0]).toHaveAttribute("aria-selected", "true");
  await userEvent.click(rows[1] as HTMLElement);
  expect(screen.getAllByRole("option")[1]).toHaveAttribute("aria-selected", "true");
});

it("filters the list by the search box", async () => {
  mount();
  await screen.findAllByRole("option");
  await userEvent.type(screen.getByLabelText("Search passes"), "ao-");
  expect(screen.getAllByRole("option")).toHaveLength(1);
  expect(screen.getByRole("option")).toHaveTextContent("AO-91");
});

it("starts from the stored minimum elevation and saves changes", async () => {
  localStorage.setItem("stams.minElevation", "20");
  const { fetchMock } = mount({ routes: { "/passes?hours=24&min_elevation=20": [iss] } });
  await screen.findAllByRole("option");
  expect(callsTo(fetchMock, "/api/v1/passes?hours=24&min_elevation=20")).toBe(1);
  expect(screen.getByLabelText("Minimum elevation")).toHaveValue(20);
  await userEvent.type(screen.getByLabelText("Minimum elevation"), "5");
  expect(localStorage.getItem("stams.minElevation")).toBe("90");
});

it("clamps the minimum elevation to 0..90 and stores the clamped value", async () => {
  mount();
  await screen.findAllByRole("option");
  const input = screen.getByLabelText("Minimum elevation");
  await userEvent.type(input, "5");
  expect(input).toHaveValue(90);
  expect(localStorage.getItem("stams.minElevation")).toBe("90");
  fireEvent.change(input, { target: { value: "-5" } });
  expect(input).toHaveValue(0);
  expect(localStorage.getItem("stams.minElevation")).toBe("0");
});

it("forgets a picked pass once it leaves the list", async () => {
  mount();
  const rows = await screen.findAllByRole("option");
  await userEvent.click(rows[1] as HTMLElement);
  const search = screen.getByLabelText("Search passes");
  await userEvent.type(search, "iss");
  expect(screen.getAllByRole("option")).toHaveLength(1);
  await userEvent.clear(search);
  const again = await screen.findAllByRole("option");
  expect(again[0]).toHaveAttribute("aria-selected", "true");
  expect(again[1]).toHaveAttribute("aria-selected", "false");
});

it("falls back to 10 for an unusable stored minimum", async () => {
  localStorage.setItem("stams.minElevation", "high");
  mount();
  await screen.findAllByRole("option");
  expect(screen.getByLabelText("Minimum elevation")).toHaveValue(10);
});

it("uses the default minimum when storage cannot be read", async () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new DOMException("blocked", "SecurityError");
  });
  mount();
  await screen.findAllByRole("option");
  expect(screen.getByLabelText("Minimum elevation")).toHaveValue(10);
});

it("keeps the typed minimum when storage cannot be written", async () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("full", "QuotaExceededError");
  });
  mount();
  await screen.findAllByRole("option");
  await userEvent.type(screen.getByLabelText("Minimum elevation"), "5");
  expect(screen.getByLabelText("Minimum elevation")).toHaveValue(90);
});

it("shows the live panel while a track is active", async () => {
  const active = { ...track("tracking"), name: "ISS" };
  mount({ track: active });
  expect(await screen.findByText("TRACKING")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Start tracking" })).not.toBeInTheDocument();
});

it("reloads the passes when the track finishes", async () => {
  const { fetchMock, connector } = mount();
  await screen.findAllByRole("option");
  await act(async () =>
    connector.options().onEvent({ type: "track.state", time: iso(0), data: track("done") }),
  );
  await waitFor(() =>
    expect(callsTo(fetchMock, "/api/v1/passes?hours=24&min_elevation=10")).toBe(2),
  );
});

const PASSES_URL = "/api/v1/passes?hours=24&min_elevation=10";

it.each([
  ["a catalog update", { type: "catalog.updated", data: { source: "celestrak", records: 3 } }],
  ["a settings change", { type: "settings.changed", data: { changed: ["location"] } }],
])("reloads the passes after %s", async (_name, event) => {
  const { fetchMock, connector } = mount();
  await screen.findAllByRole("option");
  await act(async () => connector.options().onEvent({ ...event, time: iso(0) }));
  await waitFor(() => expect(callsTo(fetchMock, PASSES_URL)).toBe(2));
});

it("reloads the passes when the track aborts", async () => {
  const { fetchMock, connector } = mount();
  await screen.findAllByRole("option");
  await publish(connector, track("aborted"));
  await waitFor(() => expect(callsTo(fetchMock, PASSES_URL)).toBe(2));
});

it("does not reload the passes for a track that is still running", async () => {
  const { fetchMock, connector } = mount();
  await screen.findAllByRole("option");
  await publish(connector, track("tracking"));
  expect(callsTo(fetchMock, PASSES_URL)).toBe(1);
});

it("shows the error when the passes cannot be loaded", async () => {
  const fetchMock = stubSnapshot({ routes: { "/satellites?enabled_only=true": [] } });
  const answer = fetchMock.getMockImplementation() as (...args: unknown[]) => Promise<Response>;
  fetchMock.mockImplementation((path: string, init?: RequestInit) =>
    path === PASSES_URL
      ? Promise.resolve(
          new Response(JSON.stringify({ detail: "no observer location" }), { status: 409 }),
        )
      : answer(path, init),
  );
  render(
    <StationProvider connect={fakeConnector().connect}>
      <Dashboard />
    </StationProvider>,
  );
  expect(await screen.findByText("no observer location")).toBeInTheDocument();
  expect(screen.queryByRole("option")).not.toBeInTheDocument();
});

it("reloads and drops a pass when its LOS passes", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const { fetchMock } = mount();
  await screen.findAllByRole("option");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(4300_000);
  });
  expect(callsTo(fetchMock, "/api/v1/passes?hours=24&min_elevation=10")).toBeGreaterThan(1);
  expect(screen.queryByRole("option", { name: /ISS/ })).not.toBeInTheDocument();
  expect(screen.getByRole("option", { name: /AO-91/ })).toBeInTheDocument();
});

function ended(passId: number | null) {
  return { ...track("done"), name: "ISS", reason: "pass complete", pass_id: passId };
}

async function publish(
  connector: ReturnType<typeof fakeConnector>,
  status: ReturnType<typeof track>,
) {
  await act(async () =>
    connector.options().onEvent({ type: "track.state", time: iso(0), data: status }),
  );
}

it("shows the live panel with the reason once a track is done", async () => {
  mount({ track: ended(7) });
  expect(await screen.findByText("pass complete")).toBeInTheDocument();
});

it("shows the live panel for an ended track without a pass id", async () => {
  mount({ track: ended(null) });
  expect(await screen.findByText("pass complete")).toBeInTheDocument();
});

it("returns to the pass panel on Dismiss and reopens for a new pass", async () => {
  const { connector } = mount({ track: ended(7) });
  await userEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
  expect(screen.queryByText("pass complete")).not.toBeInTheDocument();
  expect(await screen.findByRole("button", { name: "Start tracking" })).toBeInTheDocument();
  await publish(connector, ended(8));
  expect(await screen.findByText("pass complete")).toBeInTheDocument();
});

it("pass list rows carry schedule badges", async () => {
  mount({
    routes: {
      "/passes?hours=24&min_elevation=10": [iss, ao91],
      "/satellites?enabled_only=true": [],
      "/schedule": [
        scheduledPass({ ...iss, status: "queued" }),
        scheduledPass({ ...ao91, status: "forced" }),
      ],
    },
  });
  const rows = await screen.findAllByRole("option");
  await waitFor(() => expect(rows[0]).toHaveTextContent("QUEUED"));
  expect(rows[1]).toHaveTextContent("FORCED");
});

const issTrack = (origin: "manual" | "scheduler") => ({
  ...track("tracking"),
  origin,
  name: "ISS",
  norad_id: 25544,
  aos: iss.aos,
  los: iss.los,
  pass_id: 7,
});

it("peeking at another pass while an automatic track runs shows its panel and Preempt posts preempt true", async () => {
  const { fetchMock } = mount({ track: issTrack("scheduler") });
  await screen.findByRole("button", { name: "Stop" });
  await userEvent.click((await screen.findAllByRole("option"))[1] as HTMLElement);
  const start = await screen.findByRole("button", { name: "Start tracking" });
  await userEvent.click(start);
  await userEvent.click(await screen.findByRole("button", { name: "Preempt" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/track")).toEqual([
      expect.objectContaining({ norad_id: 43770, aos: ao91.aos, preempt: true }),
    ]),
  );
});

it("a scheduler track starting keeps the live panel when a pass is selected", async () => {
  const { connector } = mount();
  await userEvent.click((await screen.findAllByRole("option"))[1] as HTMLElement);
  await screen.findByRole("button", { name: "Start tracking" });
  await act(async () =>
    connector.options().onEvent({ type: "track.state", time: iso(0), data: issTrack("scheduler") }),
  );
  expect(await screen.findByRole("button", { name: "Stop" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Start tracking" })).not.toBeInTheDocument();
});

it("clicking the tracked row returns the live panel", async () => {
  mount({ track: issTrack("scheduler") });
  await screen.findByRole("button", { name: "Stop" });
  const rows = await screen.findAllByRole("option");
  await userEvent.click(rows[1] as HTMLElement);
  await screen.findByRole("button", { name: "Start tracking" });
  await userEvent.click(screen.getAllByRole("option")[0] as HTMLElement);
  expect(await screen.findByRole("button", { name: "Stop" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Start tracking" })).not.toBeInTheDocument();
});

/** `aos` moved by `ms` milliseconds, as a prediction from another start time would place it. */
const drift = (aos: string, ms: number): string => new Date(Date.parse(aos) + ms).toISOString();

it("matches schedule rows whose AOS differs from the pass list by a few hundred milliseconds", async () => {
  mount({
    routes: {
      "/passes?hours=24&min_elevation=10": [iss, ao91],
      "/satellites?enabled_only=true": [],
      "/schedule": [
        scheduledPass({ ...iss, aos: drift(iss.aos, 230), status: "queued" }),
        scheduledPass({ ...ao91, aos: drift(ao91.aos, -380), status: "forced" }),
      ],
    },
  });
  const rows = await screen.findAllByRole("option");
  await waitFor(() => expect(rows[0]).toHaveTextContent("QUEUED"));
  expect(rows[1]).toHaveTextContent("FORCED");
  await userEvent.click(rows[1] as HTMLElement);
  expect(await screen.findByRole("button", { name: "Unschedule" })).toBeInTheDocument();
});

it("does not match a schedule row whose AOS differs by more than a second", async () => {
  mount({
    routes: {
      "/passes?hours=24&min_elevation=10": [iss, ao91],
      "/satellites?enabled_only=true": [],
      "/schedule": [scheduledPass({ ...ao91, aos: drift(ao91.aos, 1500), status: "forced" })],
    },
  });
  const rows = await screen.findAllByRole("option");
  await userEvent.click(rows[1] as HTMLElement);
  expect(await screen.findByRole("button", { name: "Schedule" })).toBeInTheDocument();
  expect(screen.queryByText("FORCED")).not.toBeInTheDocument();
});

it("clicking the tracked row returns the live panel when the track's AOS drifted", async () => {
  mount({ track: { ...issTrack("manual"), aos: drift(iss.aos, 420) } });
  await screen.findByRole("button", { name: "Stop" });
  const rows = await screen.findAllByRole("option");
  expect(rows[0]).toHaveTextContent("TRACKING");
  await userEvent.click(rows[1] as HTMLElement);
  await screen.findByRole("button", { name: "Start tracking" });
  await userEvent.click(screen.getAllByRole("option")[0] as HTMLElement);
  expect(await screen.findByRole("button", { name: "Stop" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Start tracking" })).not.toBeInTheDocument();
});

it("clicking a pass more than a second from the track's AOS peeks at it", async () => {
  mount({ track: { ...issTrack("scheduler"), aos: drift(iss.aos, -1500) } });
  await screen.findByRole("button", { name: "Stop" });
  const rows = await screen.findAllByRole("option");
  expect(rows[0]).not.toHaveTextContent("TRACKING");
  await userEvent.click(rows[0] as HTMLElement);
  expect(await screen.findByRole("button", { name: "Start tracking" })).toBeInTheDocument();
});

it("a peek ends when the track ends and the live panel shows the result", async () => {
  const { connector } = mount({ track: issTrack("scheduler") });
  await screen.findByRole("button", { name: "Stop" });
  await userEvent.click((await screen.findAllByRole("option"))[1] as HTMLElement);
  await screen.findByRole("button", { name: "Start tracking" });
  await publish(connector, { ...issTrack("scheduler"), ...ended(7) });
  expect(await screen.findByText("pass complete")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Start tracking" })).not.toBeInTheDocument();
});
