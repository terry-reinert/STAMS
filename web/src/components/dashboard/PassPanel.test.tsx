import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";

import type { Look, Pass, SatelliteOut, ScheduledPass, Selection, Transponder } from "@/api/types";
import { PassPanel } from "@/components/dashboard/PassPanel";
import { StationProvider } from "@/store";
import {
  bodiesPosted,
  callsTo,
  fakeConnector,
  scheduledPass,
  stubSnapshot,
  track,
} from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const AOS = "2026-12-03T12:10:00Z";
const PATH_URL = `/api/v1/passes/25544/path?aos=${encodeURIComponent(AOS)}`;

function transponder(uuid: string, description: string, status = "active"): Transponder {
  return { uuid, description, status } as Transponder;
}

const satellite = {
  norad_id: 25544,
  name: "ISS",
  transponders: [transponder("t1", "FM voice"), transponder("t2", "Digipeater", "inactive")],
} as SatelliteOut;

const pass = {
  norad_id: 25544,
  name: "ISS",
  aos: AOS,
  aos_azimuth_deg: 31,
  max_time: "2026-12-03T12:15:00Z",
  max_elevation_deg: 61,
  los: "2026-12-03T12:20:00Z",
  los_azimuth_deg: 154,
  duration_s: 600,
  stale: false,
  trackable: true,
  transponder_uuid: "t1",
} as Pass;

const selection: Selection = {
  uplink: null,
  downlink_primary: "radio",
  downlink_followers: [],
  rotator: "rot",
  reasons: [{ device: null, role: "uplink", text: "no radio covers 145 MHz" }],
};

const look = (az: number, el: number): Look => ({ azimuth_deg: az, elevation_deg: el }) as Look;

function mount(
  extra: Parameters<typeof stubSnapshot>[0] = {},
  shown: Pass = pass,
  sat: SatelliteOut = satellite,
  scheduled?: ScheduledPass,
) {
  const fetchMock = stubSnapshot({
    routes: {
      [PATH_URL.replace("/api/v1", "")]: [look(31, 0), look(90, 61), look(154, 0)],
      "/roles/selection/25544?transponder=t1": selection,
      "/roles/selection/25544?transponder=t2": { ...selection, rotator: "rot2" },
    },
    ...extra,
  });
  const { connect } = fakeConnector();
  const view = render(
    <StationProvider connect={connect}>
      <PassPanel pass={shown} satellite={sat} scheduled={scheduled} />
    </StationProvider>,
  );
  const show = (next: Pass) =>
    view.rerender(
      <StationProvider connect={connect}>
        <PassPanel pass={next} satellite={sat} />
      </StationProvider>,
    );
  return Object.assign(fetchMock, { show });
}

it("shows the assignments with the reasons for missing roles", async () => {
  mount();
  expect(await screen.findByText("DN → radio")).toBeInTheDocument();
  expect(screen.getByText("ROT → rot")).toBeInTheDocument();
  expect(screen.getByText("UP → none")).toBeInTheDocument();
  expect(screen.getByText("no radio covers 145 MHz")).toBeInTheDocument();
});

it("shows the times and azimuths under the plot", async () => {
  mount();
  expect(
    await screen.findByText("AOS 12:10 az 31° · MAX 12:15 el 61° · LOS 12:20 az 154°"),
  ).toBeInTheDocument();
});

it("draws the path once it loads", async () => {
  mount();
  expect(await screen.findByTestId("sky-peak")).toBeInTheDocument();
  expect(screen.getByTestId("sky-aos")).toBeInTheDocument();
});

it("refetches the selection for another transponder", async () => {
  const fetchMock = mount();
  await screen.findByText("ROT → rot");
  await userEvent.click(screen.getByRole("combobox"));
  await userEvent.click(await screen.findByRole("option", { name: /Digipeater \(inactive\)/ }));
  expect(await screen.findByText("ROT → rot2")).toBeInTheDocument();
  expect(callsTo(fetchMock, "/api/v1/roles/selection/25544?transponder=t2")).toBe(1);
});

it("starts tracking with the pass and transponder", async () => {
  const fetchMock = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Start tracking" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/track")).toEqual([
      { norad_id: 25544, aos: AOS, transponder: "t1" },
    ]),
  );
});

it("toasts the detail of a refused start and re-enables the button", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  mount({ posts: { "/track": { status: 409, body: { detail: "a track is already running" } } } });
  const button = await screen.findByRole("button", { name: "Start tracking" });
  await userEvent.click(button);
  await waitFor(() => expect(error).toHaveBeenCalledWith("a track is already running"));
  expect(button).toBeEnabled();
});

it("pre-positions the rotator", async () => {
  const fetchMock = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Pre-position" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/track/preposition")).toEqual([
      { norad_id: 25544, aos: AOS },
    ]),
  );
});

it("disables Start for a satellite that is not trackable", async () => {
  const fetchMock = mount({}, { ...pass, trackable: false });
  const start = await screen.findByRole("button", { name: "Start tracking" });
  expect(start).toBeDisabled();
  expect(screen.getByText(/Not trackable/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Pre-position" })).toBeEnabled();
  await userEvent.click(start);
  expect(bodiesPosted(fetchMock, "/api/v1/track")).toEqual([]);
});

it("shows the role-selection failure and drops it when the transponder changes", async () => {
  const fetchMock = stubSnapshot({
    routes: {
      [PATH_URL.replace("/api/v1", "")]: [look(31, 0)],
      "/roles/selection/25544?transponder=t2": selection,
    },
  });
  const answer = fetchMock.getMockImplementation() as (...args: unknown[]) => Promise<Response>;
  fetchMock.mockImplementation((path: string, init?: RequestInit) =>
    path === "/api/v1/roles/selection/25544?transponder=t1"
      ? Promise.resolve(
          new Response(JSON.stringify({ detail: "no rotator covers this pass" }), { status: 409 }),
        )
      : answer(path, init),
  );
  render(
    <StationProvider connect={fakeConnector().connect}>
      <PassPanel pass={pass} satellite={satellite} />
    </StationProvider>,
  );
  expect(await screen.findByText("no rotator covers this pass")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("combobox"));
  await userEvent.click(await screen.findByRole("option", { name: /Digipeater/ }));
  expect(await screen.findByText("ROT → rot")).toBeInTheDocument();
  expect(screen.queryByText("no rotator covers this pass")).not.toBeInTheDocument();
});

it("falls back to the new default when the chosen transponder is gone after a reload", async () => {
  const sat = { ...satellite, transponders: [...satellite.transponders] };
  const fetchMock = mount({}, pass, sat);
  await screen.findByText("ROT → rot");
  await userEvent.click(screen.getByRole("combobox"));
  await userEvent.click(await screen.findByRole("option", { name: /Digipeater/ }));
  await screen.findByText("ROT → rot2");
  sat.transponders = [transponder("t1", "FM voice"), transponder("t3", "Beacon")];
  fetchMock.show({ ...pass, transponder_uuid: "t3" });
  await userEvent.click(await screen.findByRole("button", { name: "Start tracking" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/track")).toEqual([
      { norad_id: 25544, aos: AOS, transponder: "t3" },
    ]),
  );
}, 15_000);

const scheduleRow = (overrides: Partial<ScheduledPass>) =>
  scheduledPass({ aos: AOS, transponder_uuid: "t1", ...overrides });

it("schedule button forces the pass", async () => {
  const success = vi.spyOn(toast, "success").mockReturnValue("id");
  const fetchMock = mount({}, pass, satellite, scheduleRow({ status: "queued" }));
  await userEvent.click(await screen.findByRole("button", { name: "Schedule" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/schedule/force")).toEqual([
      { norad_id: 25544, aos: AOS, forced: true },
    ]),
  );
  expect(success).toHaveBeenCalledWith("Pass scheduled");
});

it("unschedule button unforces", async () => {
  const success = vi.spyOn(toast, "success").mockReturnValue("id");
  const fetchMock = mount({}, pass, satellite, scheduleRow({ status: "forced" }));
  await userEvent.click(await screen.findByRole("button", { name: "Unschedule" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/schedule/force")).toEqual([
      { norad_id: 25544, aos: AOS, forced: false },
    ]),
  );
  expect(success).toHaveBeenCalledWith("Pass unscheduled");
});

it("schedule disabled for an untrackable pass", async () => {
  mount({}, { ...pass, trackable: false });
  expect(await screen.findByRole("button", { name: "Schedule" })).toBeDisabled();
});

it.each(["running", "done"] as const)("schedule disabled for a %s pass", async (status) => {
  mount({}, pass, satellite, scheduleRow({ status }));
  expect(await screen.findByRole("button", { name: "Schedule" })).toBeDisabled();
});

it("toasts a refused schedule request", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  mount(
    { posts: { "/schedule/force": { status: 409, body: { detail: "pass is running" } } } },
    pass,
    satellite,
    scheduleRow({ status: "queued" }),
  );
  await userEvent.click(await screen.findByRole("button", { name: "Schedule" }));
  await waitFor(() => expect(error).toHaveBeenCalledWith("pass is running"));
});

it.each([
  [{ status: "queued" }, "Queued"],
  [{ status: "forced" }, "Forced"],
  [
    { status: "skipped", reason: "below the minimum elevation" },
    "Skipped: below the minimum elevation",
  ],
  [{ status: "candidate", reason: "no rotator" }, "Not queued: no rotator"],
] as const)("status line shows %j", async (overrides, text) => {
  mount({}, pass, satellite, scheduleRow(overrides));
  expect(await screen.findByText(text)).toBeInTheDocument();
});

it("shows nothing for a candidate without a reason", async () => {
  mount({}, pass, satellite, scheduleRow({ status: "candidate" }));
  await screen.findByRole("button", { name: "Schedule" });
  expect(screen.queryByText(/Queued|Forced|Skipped|Not queued/)).not.toBeInTheDocument();
});

it("a forced pass waits for a running manual track", async () => {
  mount(
    { track: { ...track("tracking"), origin: "manual", name: "AO-91" } },
    pass,
    satellite,
    scheduleRow({ status: "forced" }),
  );
  expect(await screen.findByText("Forced: waits for the manual track")).toBeInTheDocument();
});

it("start over an automatic track asks for confirmation then preempts", async () => {
  const fetchMock = mount({ track: { ...track("tracking"), origin: "scheduler", name: "AO-91" } });
  const start = await screen.findByRole("button", { name: "Start tracking" });
  await waitFor(() => expect(start).toBeEnabled());
  await userEvent.click(start);
  expect(await screen.findByText("Cut the running pass short?")).toBeInTheDocument();
  expect(
    screen.getByText("The automatic pass of AO-91 will be aborted and recorded as preempted."),
  ).toBeInTheDocument();
  expect(bodiesPosted(fetchMock, "/api/v1/track")).toEqual([]);
  await userEvent.click(screen.getByRole("button", { name: "Preempt" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/track")).toEqual([
      { norad_id: 25544, aos: AOS, transponder: "t1", preempt: true },
    ]),
  );
});

it("cancelling the preempt dialog posts nothing", async () => {
  const fetchMock = mount({ track: { ...track("tracking"), origin: "scheduler", name: "AO-91" } });
  const start = await screen.findByRole("button", { name: "Start tracking" });
  await waitFor(() => expect(start).toBeEnabled());
  await userEvent.click(start);
  await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  expect(bodiesPosted(fetchMock, "/api/v1/track")).toEqual([]);
});

it("start over a manual track stays disabled", async () => {
  mount({ track: { ...track("tracking"), origin: "manual" } });
  const start = await screen.findByRole("button", { name: "Start tracking" });
  await waitFor(() => expect(start).toBeDisabled());
});
