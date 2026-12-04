import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";

import type { Look, SatelliteOut, TrackStatus, Transponder } from "@/api/types";
import { LivePanel } from "@/components/dashboard/LivePanel";
import { StationProvider, useTrack } from "@/store";
import { bodiesPatched, fakeConnector, requestsWith, stubSnapshot } from "@/test/fixtures";
import type { Snapshot } from "@/test/fixtures";

afterEach(() => {
  vi.useRealTimers();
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

function StoreLive({ onDismiss }: { onDismiss: () => void }) {
  const track = useTrack();
  return track === null ? null : (
    <LivePanel track={track} satellite={satellite} path={path} onDismiss={onDismiss} />
  );
}

function mount(track: TrackStatus, onDismiss = vi.fn(), posts: Snapshot["posts"] = {}) {
  const fetchMock = stubSnapshot({ track, posts });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <StoreLive onDismiss={onDismiss} />
    </StationProvider>,
  );
  return { fetchMock, onDismiss };
}

/** Answer each calibration patch with the track carrying the offsets it sent. */
function echoCalibration(fetchMock: ReturnType<typeof vi.fn>): void {
  const base = fetchMock.getMockImplementation() as (...args: unknown[]) => Promise<Response>;
  fetchMock.mockImplementation((url: string, init?: RequestInit) => {
    if (url !== "/api/v1/track/calibration") {
      return base(url, init);
    }
    const sent = JSON.parse(String(init?.body)) as { cal_down_hz: number; cal_up_hz: number };
    return Promise.resolve(new Response(JSON.stringify({ ...tracking, ...sent })));
  });
}

it("shows the live numbers, offsets, and state", async () => {
  mount(tracking);
  await screen.findByText("145.950.000");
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

it("shows a dash for frequencies that are not tuned", async () => {
  mount({ ...tracking, f_down_sat: null, f_down_radio: null, f_up_sat: null, f_up_radio: null });
  await screen.findByText("TRACKING");
  expect(screen.getAllByText("—")).toHaveLength(2);
});

it("lists the followers", async () => {
  mount({ ...tracking, followers: ["a", "b"] });
  expect(await screen.findByText("followers: a, b")).toBeInTheDocument();
});

it("patches the calibration with the nudged downlink offset", async () => {
  const { fetchMock } = mount(tracking);
  echoCalibration(fetchMock);
  await userEvent.click((await screen.findAllByRole("button", { name: "+10" }))[0] as HTMLElement);
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/track/calibration")).toEqual([
      { cal_down_hz: 10, cal_up_hz: 0 },
    ]),
  );
});

it("builds a second nudge on the first reply without waiting for a tick", async () => {
  const { fetchMock } = mount(tracking);
  echoCalibration(fetchMock);
  const plus10 = (await screen.findAllByRole("button", { name: "+10" }))[0] as HTMLElement;
  await userEvent.click(plus10);
  await waitFor(() => expect(screen.getByText("10 Hz")).toBeInTheDocument());
  await userEvent.click(plus10);
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/track/calibration")).toEqual([
      { cal_down_hz: 10, cal_up_hz: 0 },
      { cal_down_hz: 20, cal_up_hz: 0 },
    ]),
  );
});

it("shows a dash for an unset calibration", async () => {
  mount({ ...tracking, cal_down_hz: null, cal_up_hz: null });
  await screen.findByText("CAL DN");
  expect(screen.queryByText("0 Hz")).not.toBeInTheDocument();
  expect(screen.getAllByText("—")).toHaveLength(2);
});

it("hides the nudges when tuning is off or the pass has ended", async () => {
  mount({ ...tracking, tuning: "off" });
  await screen.findByText("TRACKING");
  expect(screen.queryByText("CAL DN")).not.toBeInTheDocument();
});

it("stops the track", async () => {
  const { fetchMock } = mount(tracking);
  await userEvent.click(await screen.findByRole("button", { name: "Stop" }));
  await waitFor(() => expect(requestsWith(fetchMock, "DELETE", "/api/v1/track")).toBe(1));
});

it("offers park and dismiss after the pass ends", async () => {
  const { fetchMock, onDismiss } = mount({ ...tracking, state: "done", reason: "pass complete" });
  expect(await screen.findByText("pass complete")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
  expect(screen.queryByText("CAL DN")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Park" }));
  await waitFor(() => expect(requestsWith(fetchMock, "POST", "/api/v1/devices/rot/park")).toBe(1));
  await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(onDismiss).toHaveBeenCalled();
});

it("counts the LOS down every second", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-03T12:00:00Z"));
  mount({ ...tracking, los: "2026-12-03T12:10:00Z" });
  // findBy would hang under fake timers, so flush the snapshot fetch explicitly.
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(screen.getByText("LOS 10m 0s")).toBeInTheDocument();
  act(() => {
    vi.advanceTimersByTime(1000);
  });
  expect(screen.getByText("LOS 9m 59s")).toBeInTheDocument();
});

it("ignores nudges while a calibration is pending", async () => {
  const { fetchMock } = mount(tracking);
  let resolvePatch: ((response: Response) => void) | null = null;
  const base = fetchMock.getMockImplementation() as (...args: unknown[]) => Promise<Response>;
  fetchMock.mockImplementation((url: string, init?: RequestInit) =>
    url === "/api/v1/track/calibration"
      ? new Promise<Response>((resolve) => {
          resolvePatch = resolve;
        })
      : base(url, init),
  );
  const plus10 = (await screen.findAllByRole("button", { name: "+10" }))[0] as HTMLElement;
  await userEvent.click(plus10);
  await waitFor(() => expect(plus10).toBeDisabled());
  await userEvent.click(plus10);
  expect(bodiesPatched(fetchMock, "/api/v1/track/calibration")).toHaveLength(1);
  await act(async () => resolvePatch?.(new Response(JSON.stringify(tracking), { status: 200 })));
  await waitFor(() => expect(plus10).toBeEnabled());
});

it("toasts the detail of a refused stop", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  const { fetchMock } = mount(tracking, vi.fn(), {
    "/track": { status: 409, body: { detail: "no track is running" } },
  });
  await userEvent.click(await screen.findByRole("button", { name: "Stop" }));
  await waitFor(() => expect(error).toHaveBeenCalledWith("no track is running"));
  expect(requestsWith(fetchMock, "DELETE", "/api/v1/track")).toBe(1);
});

it("toasts the detail of a refused park and keeps the actions", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  mount({ ...tracking, state: "done" }, vi.fn(), {
    "/devices/rot/park": { status: 409, body: { detail: "rotator is faulted" } },
  });
  await userEvent.click(await screen.findByRole("button", { name: "Park" }));
  await waitFor(() => expect(error).toHaveBeenCalledWith("rotator is faulted"));
  expect(screen.getByRole("button", { name: "Park" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Dismiss" })).toBeEnabled();
});

it("shows the AUTO tag for a scheduler track", async () => {
  mount({ ...tracking, origin: "scheduler" });
  expect(await screen.findByText("AUTO")).toBeInTheDocument();
});

it("shows no AUTO tag for a manual track", async () => {
  mount({ ...tracking, origin: "manual" });
  await screen.findByText("TRACKING");
  expect(screen.queryByText("AUTO")).not.toBeInTheDocument();
});
