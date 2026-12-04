import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { ManualControl } from "@/components/station/ManualControl";
import { StationProvider } from "@/store";
import {
  bodiesPosted,
  device,
  fakeConnector,
  requestsWith,
  rotator,
  stubSnapshot,
} from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount() {
  const fetchMock = stubSnapshot({
    devices: [rotator("rot", "connected"), device("radio", "connected")],
    routes: { "/devices/rot/position": { azimuth_deg: 12.34, elevation_deg: 4.5 } },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <ManualControl />
    </StationProvider>,
  );
  return fetchMock;
}

it("tunes the radio to the parsed frequency", async () => {
  const fetchMock = mount();
  await screen.findByRole("combobox", { name: "Radio" });
  await userEvent.type(screen.getByLabelText("MHz"), "145.950");
  await userEvent.click(screen.getByRole("button", { name: "Set" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/devices/radio/frequency")).toEqual([
      { vfo: "main", hz: 145_950_000 },
    ]),
  );
});

it("keeps Set disabled for text that is not a frequency", async () => {
  mount();
  await userEvent.type(screen.getByLabelText("MHz"), "abc");
  expect(screen.getByRole("button", { name: "Set" })).toBeDisabled();
  expect(screen.getByText("enter MHz")).toBeInTheDocument();
});

it("tunes the chosen VFO", async () => {
  const fetchMock = mount();
  await screen.findByRole("combobox", { name: "Radio" });
  await userEvent.click(screen.getByRole("combobox", { name: "VFO" }));
  await userEvent.click(await screen.findByRole("option", { name: "sub" }));
  await userEvent.type(screen.getByLabelText("MHz"), "435.8");
  await userEvent.click(screen.getByRole("button", { name: "Set" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/devices/radio/frequency")).toEqual([
      { vfo: "sub", hz: 435_800_000 },
    ]),
  );
});

it("sets the mode", async () => {
  const fetchMock = mount();
  await screen.findByRole("combobox", { name: "Radio" });
  await userEvent.click(screen.getByRole("combobox", { name: "Mode" }));
  await userEvent.click(await screen.findByRole("option", { name: "fm" }));
  await userEvent.click(screen.getByRole("button", { name: "Set mode" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/devices/radio/mode")).toEqual([
      { vfo: "main", mode: "fm" },
    ]),
  );
});

it("points the rotator", async () => {
  const fetchMock = mount();
  await screen.findByRole("combobox", { name: "Rotator" });
  await userEvent.type(screen.getByLabelText("az"), "120");
  await userEvent.type(screen.getByLabelText("el"), "30");
  await userEvent.click(screen.getByRole("button", { name: "Go" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/devices/rot/rotor")).toEqual([
      { azimuth_deg: 120, elevation_deg: 30 },
    ]),
  );
});

it("keeps Go disabled until both angles are numbers", async () => {
  mount();
  await screen.findByRole("combobox", { name: "Rotator" });
  await userEvent.type(screen.getByLabelText("az"), "120");
  expect(screen.getByRole("button", { name: "Go" })).toBeDisabled();
});

it("parks the rotator", async () => {
  const fetchMock = mount();
  await screen.findByRole("combobox", { name: "Rotator" });
  await userEvent.click(screen.getByRole("button", { name: "Park" }));
  await waitFor(() => expect(requestsWith(fetchMock, "POST", "/api/v1/devices/rot/park")).toBe(1));
});

it("reads and shows the rotator position", async () => {
  mount();
  await screen.findByRole("combobox", { name: "Rotator" });
  await userEvent.click(screen.getByRole("button", { name: "Read" }));
  expect(await screen.findByText("az 12.3° el 4.5°")).toBeInTheDocument();
});

it.each(["0x10", "1e2", " "])("keeps Go disabled for the angle %j", async (text) => {
  mount();
  await screen.findByRole("combobox", { name: "Rotator" });
  await userEvent.type(screen.getByLabelText("az"), text);
  await userEvent.type(screen.getByLabelText("el"), "30");
  expect(screen.getByRole("button", { name: "Go" })).toBeDisabled();
});

it("accepts a signed decimal angle", async () => {
  const fetchMock = mount();
  await screen.findByRole("combobox", { name: "Rotator" });
  await userEvent.type(screen.getByLabelText("az"), "-12.5");
  await userEvent.type(screen.getByLabelText("el"), "+3.");
  await userEvent.click(screen.getByRole("button", { name: "Go" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/devices/rot/rotor")).toEqual([
      { azimuth_deg: -12.5, elevation_deg: 3 },
    ]),
  );
});
