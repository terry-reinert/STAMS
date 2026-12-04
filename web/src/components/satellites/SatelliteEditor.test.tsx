import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";

import type { SatelliteOut } from "@/api/types";
import { SatelliteEditor } from "@/components/satellites/SatelliteEditor";
import { StationProvider } from "@/store";
import {
  bodiesPatched,
  device,
  fakeConnector,
  rotator,
  satellite,
  stubSnapshot,
  transponder,
} from "@/test/fixtures";
import type { Snapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function build(): SatelliteOut {
  const sat = satellite(25544, "ISS");
  sat.transponders = [transponder("u1", "FM voice"), transponder("u2", "APRS")];
  sat.config.transponders = [{ uuid: "u2", callsign: "RS0ISS" }];
  return sat;
}

function mount(replies: Snapshot["posts"] = {}, sat: SatelliteOut = build()) {
  const onSaved = vi.fn();
  const posts = { [`/satellites/${sat.norad_id}`]: { status: 200, body: sat }, ...replies };
  const fetchMock = stubSnapshot({
    devices: [device("ic9100", "connected"), rotator("rot", "connected")],
    posts,
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <SatelliteEditor satellite={sat} onSaved={onSaved} />
    </StationProvider>,
  );
  return { fetchMock, onSaved };
}

it("lists transponders with ranges and flags the overridden one", async () => {
  mount();
  expect(await screen.findByText("FM voice")).toBeInTheDocument();
  expect(screen.getAllByText("DN 145.800.000 · fm")).toHaveLength(2);
  expect(screen.getAllByText("override")).toHaveLength(1);
});

it("saves a changed priority with the existing overrides", async () => {
  const { fetchMock, onSaved } = mount();
  const priority = await screen.findByLabelText("Priority");
  await userEvent.clear(priority);
  await userEvent.type(priority, "5");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")).toEqual([
      { priority: 5, transponders: [{ uuid: "u2", callsign: "RS0ISS" }] },
    ]),
  );
  await waitFor(() => expect(onSaved).toHaveBeenCalled());
});

it("adds a dialog override for a uuid to the list sent", async () => {
  const { fetchMock } = mount();
  await screen.findByText("FM voice");
  await userEvent.click(screen.getAllByRole("button", { name: "Edit" })[0] as HTMLElement);
  const dialog = await screen.findByRole("dialog");
  const callsign = within(dialog).getByLabelText("Callsign");
  await userEvent.type(callsign, "N0CALL");
  await userEvent.click(within(dialog).getByRole("button", { name: "Apply" }));
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => {
    const [body] = bodiesPatched(fetchMock, "/api/v1/satellites/25544") as {
      transponders: { uuid: string; callsign?: string }[];
    }[];
    expect(body?.transponders).toEqual([
      { uuid: "u2", callsign: "RS0ISS" },
      { uuid: "u1", callsign: "N0CALL" },
    ]);
  });
});

it("removes an override with Clear override", async () => {
  const { fetchMock } = mount();
  await screen.findByText("APRS");
  await userEvent.click(screen.getAllByRole("button", { name: "Edit" })[1] as HTMLElement);
  const dialog = await screen.findByRole("dialog");
  await userEvent.click(within(dialog).getByRole("button", { name: "Clear override" }));
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")).toEqual([{ transponders: [] }]),
  );
});

it("sends the full device override map and drops a key set to default", async () => {
  const sat = build();
  sat.config.device_overrides = { rotator: "rot", uplink: "ic9100" };
  const { fetchMock } = mount({}, sat);
  const trigger = await screen.findByRole("combobox", { name: "Rotator" });
  await userEvent.click(trigger);
  await userEvent.click(await screen.findByRole("option", { name: "default" }));
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")).toEqual([
      {
        device_overrides: { uplink: "ic9100" },
        transponders: [{ uuid: "u2", callsign: "RS0ISS" }],
      },
    ]),
  );
});

it("places a server field error under its input and keeps Save from double-sending", async () => {
  const { fetchMock } = mount({
    "/satellites/25544": {
      status: 422,
      body: { detail: [{ field: "satellites[3].priority", message: "must be at most 100" }] },
    },
  });
  const priority = await screen.findByLabelText("Priority");
  await userEvent.clear(priority);
  await userEvent.type(priority, "500");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("must be at most 100")).toBeInTheDocument();
  expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")).toHaveLength(1);
});

it("toasts a failure that matches no field", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  mount({ "/satellites/25544": { status: 404, body: { detail: "no satellite 25544" } } });
  await userEvent.type(await screen.findByLabelText("Priority"), "1");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(error).toHaveBeenCalledWith("no satellite 25544"));
});

it("disables Save and sends one patch while a save is in flight", async () => {
  const { fetchMock, onSaved } = mount();
  let finish: ((response: Response) => void) | null = null;
  const answer = fetchMock.getMockImplementation() as (...args: unknown[]) => Promise<Response>;
  fetchMock.mockImplementation((path: string, init?: RequestInit) =>
    init?.method === "PATCH"
      ? new Promise<Response>((resolve) => {
          finish = resolve;
        })
      : answer(path, init),
  );
  const priority = await screen.findByLabelText("Priority");
  await userEvent.clear(priority);
  await userEvent.type(priority, "5");
  const save = screen.getByRole("button", { name: "Save" });
  await userEvent.click(save);
  await waitFor(() => expect(save).toBeDisabled());
  await userEvent.click(save);
  expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")).toHaveLength(1);
  expect(onSaved).not.toHaveBeenCalled();
  await act(async () => finish?.(Response.json(build())));
  await waitFor(() => expect(save).toBeEnabled());
  expect(onSaved).toHaveBeenCalledTimes(1);
});

it("sends no override for a transponder applied untouched", async () => {
  const { fetchMock } = mount();
  await screen.findByText("FM voice");
  await userEvent.click(screen.getAllByRole("button", { name: "Edit" })[0] as HTMLElement);
  const dialog = await screen.findByRole("dialog");
  await userEvent.click(within(dialog).getByRole("button", { name: "Apply" }));
  expect(screen.getAllByText("override")).toHaveLength(1);
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")).toEqual([
      { transponders: [{ uuid: "u2", callsign: "RS0ISS" }] },
    ]),
  );
});

it("rejects a decimal calibration or retune threshold and sends nothing", async () => {
  const { fetchMock } = mount();
  await screen.findByText("FM voice");
  await userEvent.click(screen.getAllByRole("button", { name: "Edit" })[0] as HTMLElement);
  const dialog = await screen.findByRole("dialog");
  await userEvent.type(within(dialog).getByLabelText("Downlink calibration (Hz)"), "1.5");
  await userEvent.type(within(dialog).getByLabelText("Retune threshold (Hz)"), "20.5");
  await userEvent.click(within(dialog).getByRole("button", { name: "Apply" }));
  expect(within(dialog).getAllByText("must be a whole number")).toHaveLength(2);
  expect(screen.getAllByText("override")).toHaveLength(1);
  expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")).toEqual([]);
});

it("resyncs the draft when the saved config changes", async () => {
  const sat = build();
  stubSnapshot();
  const { rerender } = render(
    <StationProvider connect={fakeConnector().connect}>
      <SatelliteEditor satellite={sat} onSaved={vi.fn()} />
    </StationProvider>,
  );
  const priority = await screen.findByLabelText("Priority");
  await userEvent.clear(priority);
  await userEvent.type(priority, "7");
  const changed = { ...sat, config: { ...sat.config, priority: 3 } };
  rerender(
    <StationProvider connect={fakeConnector().connect}>
      <SatelliteEditor satellite={changed} onSaved={vi.fn()} />
    </StationProvider>,
  );
  expect(screen.getByLabelText("Priority")).toHaveValue(3);
});
