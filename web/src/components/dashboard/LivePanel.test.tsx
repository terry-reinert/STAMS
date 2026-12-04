import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import type { Look, SatelliteOut, TrackStatus, Transponder } from "@/api/types";
import { LivePanel } from "@/components/dashboard/LivePanel";
import { bodiesPatched, requestsWith, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const satellite = {
  norad_id: 25544,
  name: "ISS",
  transponders: [
    { uuid: "t1", description: "FM voice", uplink_mode: "FM", downlink_mode: "FM" } as Transponder,
  ],
} as SatelliteOut;

const path = [
  { azimuth_deg: 31, elevation_deg: 0 },
  { azimuth_deg: 90, elevation_deg: 61 },
] as Look[];

const tracking = {
  state: "tracking",
  norad_id: 25544,
  name: "ISS",
  aos: "2026-12-03T12:10:00Z",
  los: "2099-12-03T12:20:00Z",
  max_elevation_deg: 61,
  rotator: "rot",
  commanded: { azimuth_deg: 143.2, elevation_deg: 38.7 },
  readback: { azimuth_deg: 142.9, elevation_deg: 38.5 },
  look: { azimuth_deg: 143.24, elevation_deg: 38.7, range_km: 1842.4 } as Look,
  reason: null,
  transponder_uuid: "t1",
  uplink: "ic9100",
  downlink: "ic9100",
  followers: [],
  f_down_sat: 145950000,
  f_down_radio: 145947300,
  f_up_sat: 435000000,
  f_up_radio: 435008100,
  retune_count: 12,
  tuning: "full",
  cal_down_hz: 0,
  cal_up_hz: 0,
} as unknown as TrackStatus;

function mount(track: TrackStatus, onDismiss = vi.fn()) {
  const fetchMock = stubSnapshot();
  render(<LivePanel track={track} satellite={satellite} path={path} onDismiss={onDismiss} />);
  return { fetchMock, onDismiss };
}

it("shows the live numbers, offsets, and state", () => {
  mount(tracking);
  expect(screen.getByText("145.950.000")).toBeInTheDocument();
  expect(screen.getByText("−2.7 kHz")).toBeInTheDocument();
  expect(screen.getByText("+8.1 kHz")).toBeInTheDocument();
  expect(screen.getByText("143.2°")).toBeInTheDocument();
  expect(screen.getByText("38.7°")).toBeInTheDocument();
  expect(screen.getByText("1842 km")).toBeInTheDocument();
  expect(screen.getByText("TRACKING")).toBeInTheDocument();
  expect(screen.getByText(/12 retunes/)).toBeInTheDocument();
  expect(screen.getByText("ISS · FM voice")).toBeInTheDocument();
  expect(screen.getByText(/cmd 143.2° \/ 38.7° · read 142.9° \/ 38.5°/)).toBeInTheDocument();
  expect(screen.getByTestId("sky-marker")).toBeInTheDocument();
});

it("shows a dash for frequencies that are not tuned", () => {
  mount({ ...tracking, f_down_sat: null, f_down_radio: null, f_up_sat: null, f_up_radio: null });
  expect(screen.getAllByText("—")).toHaveLength(2);
});

it("lists the followers", () => {
  mount({ ...tracking, followers: ["a", "b"] });
  expect(screen.getByText("followers: a, b")).toBeInTheDocument();
});

it("patches the calibration with the nudged downlink offset", async () => {
  const { fetchMock } = mount(tracking);
  await userEvent.click(screen.getAllByRole("button", { name: "+10" })[0] as HTMLElement);
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/track/calibration")).toEqual([
      { cal_down_hz: 10, cal_up_hz: 0 },
    ]),
  );
});

it("stops the track", async () => {
  const { fetchMock } = mount(tracking);
  await userEvent.click(screen.getByRole("button", { name: "Stop" }));
  await waitFor(() => expect(requestsWith(fetchMock, "DELETE", "/api/v1/track")).toBe(1));
});

it("offers park and dismiss after the pass ends", async () => {
  const { fetchMock, onDismiss } = mount({ ...tracking, state: "done", reason: "pass complete" });
  expect(screen.getByText("pass complete")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Park" }));
  await waitFor(() => expect(requestsWith(fetchMock, "POST", "/api/v1/devices/rot/park")).toBe(1));
  await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(onDismiss).toHaveBeenCalled();
});

it("counts the LOS down every second", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-03T12:00:00Z"));
  mount({ ...tracking, los: "2026-12-03T12:10:00Z" });
  expect(screen.getByText("LOS 10m 0s")).toBeInTheDocument();
  act(() => {
    vi.advanceTimersByTime(1000);
  });
  expect(screen.getByText("LOS 9m 59s")).toBeInTheDocument();
  vi.useRealTimers();
});

it("ignores nudges while a calibration is pending", async () => {
  let resolvePatch: ((response: Response) => void) | null = null;
  const fetchMock = vi.fn(
    () =>
      new Promise<Response>((resolve) => {
        resolvePatch = resolve;
      }),
  );
  vi.stubGlobal("fetch", fetchMock);
  render(<LivePanel track={tracking} satellite={satellite} path={path} onDismiss={vi.fn()} />);
  const plus10 = screen.getAllByRole("button", { name: "+10" })[0] as HTMLElement;
  await userEvent.click(plus10);
  await waitFor(() => expect(plus10).toBeDisabled());
  await userEvent.click(plus10);
  expect(bodiesPatched(fetchMock, "/api/v1/track/calibration")).toHaveLength(1);
  await act(async () => resolvePatch?.(new Response(JSON.stringify(tracking), { status: 200 })));
  await waitFor(() => expect(plus10).toBeEnabled());
});
