import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";

import type { DeviceOut, Role } from "@/api/types";
import { StationPanel } from "@/components/dashboard/StationPanel";
import { formatUtcTime } from "@/lib/format";
import { StationProvider } from "@/store";
import {
  bodiesPatched,
  decoder,
  device,
  fakeConnector,
  requestsWith,
  scheduledPass,
  settings,
  source,
  stubSnapshot,
} from "@/test/fixtures";
import type { Snapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function radio(
  name: string,
  state: DeviceOut["health"]["state"],
  roles: Role[],
  lastValue: string | null = null,
) {
  const out = device(name, state);
  return {
    ...out,
    config: { ...out.config, roles },
    health: { ...out.health, last_value: lastValue },
  } as DeviceOut;
}

function mount(snapshot: Snapshot) {
  const fetchMock = stubSnapshot(snapshot);
  render(
    <StationProvider connect={fakeConnector().connect}>
      <StationPanel />
    </StationProvider>,
  );
  return fetchMock;
}

async function rowOf(text: string): Promise<HTMLElement> {
  const row = (await screen.findByText(text)).closest("li");
  if (row === null) {
    throw new Error(`no row for ${text}`);
  }
  return row;
}

it("lists each device with its state dot, role badges, and last value", async () => {
  mount({
    devices: [
      radio("ic9100", "connected", ["uplink", "downlink"], "435.000.000"),
      radio("rot", "faulted", ["rotator"]),
    ],
  });
  const ic9100 = await rowOf("ic9100");
  expect(within(ic9100).getByTitle("ic9100: connected")).toHaveAttribute("data-state", "connected");
  expect(within(ic9100).getByText("uplink")).toBeInTheDocument();
  expect(within(ic9100).getByText("downlink")).toBeInTheDocument();
  expect(within(ic9100).getByText("435.000.000")).toBeInTheDocument();
  const rot = await rowOf("rot");
  expect(within(rot).getByTitle("rot: faulted")).toHaveAttribute("data-state", "faulted");
  expect(within(rot).getByText("rotator")).toBeInTheDocument();
});

it("shows no value for a device that has not reported one", async () => {
  mount({ devices: [radio("rot", "connected", ["rotator"])] });
  const row = await rowOf("rot");
  expect(row.querySelector(".num")).toBeNull();
});

it("shows how long ago a source last succeeded", async () => {
  const lastOk = new Date(Date.now() - 3 * 3600_000).toISOString();
  mount({ sources: [{ ...source("celestrak"), last_ok: lastOk }, source("amsat")] });
  expect(await rowOf("celestrak")).toHaveTextContent("ok 3h ago");
  expect(await rowOf("amsat")).toHaveTextContent("never run");
});

it("shows a source error and a halted source with its message", async () => {
  mount({
    sources: [
      { ...source("celestrak"), last_error: "timed out" },
      { ...source("amsat"), halted: true, message: "blocked by operator", last_error: "ignored" },
    ],
  });
  expect(await rowOf("celestrak")).toHaveTextContent("error: timed out");
  expect(await rowOf("amsat")).toHaveTextContent("halted: blocked by operator");
});

it("requests a refresh of the named source, encoding the name", async () => {
  const fetchMock = mount({ sources: [source("satnogs tle")] });
  const row = await rowOf("satnogs tle");
  await userEvent.click(within(row).getByRole("button", { name: "refresh" }));
  await waitFor(() =>
    expect(requestsWith(fetchMock, "POST", "/api/v1/sources/satnogs%20tle/refresh")).toBe(1),
  );
});

it("toasts the detail of a refused refresh", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  const fetchMock = mount({
    sources: [source("celestrak")],
    posts: { "/sources/celestrak/refresh": { status: 409, body: { detail: "refresh running" } } },
  });
  const row = await rowOf("celestrak");
  await userEvent.click(within(row).getByRole("button", { name: "refresh" }));
  await waitFor(() => expect(error).toHaveBeenCalledWith("refresh running"));
  expect(requestsWith(fetchMock, "POST", "/api/v1/sources/celestrak/refresh")).toBe(1);
});

it("auto switch patches settings", async () => {
  const fetchMock = mount({ settings: settings(null) });
  const auto = await screen.findByRole("switch", { name: "AUTO" });
  await waitFor(() => expect(auto).toBeEnabled());
  expect(auto).not.toBeChecked();
  await userEvent.click(auto);
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([{ scheduler: { auto: true } }]),
  );
});

it("toasts a refused auto switch", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  mount({
    settings: settings(null),
    posts: { "/settings": { status: 422, body: { detail: "scheduler needs a location" } } },
  });
  const auto = await screen.findByRole("switch", { name: "AUTO" });
  await waitFor(() => expect(auto).toBeEnabled());
  await userEvent.click(auto);
  await waitFor(() => expect(error).toHaveBeenCalledWith("scheduler needs a location"));
  await waitFor(() => expect(auto).not.toBeChecked());
});

it("shows the next pass", async () => {
  const aos = new Date(Date.now() + 3600_000).toISOString();
  mount({
    routes: {
      "/schedule": [
        scheduledPass({ status: "done" }),
        scheduledPass({ name: "AO-91", aos, status: "queued" }),
      ],
    },
  });
  const label = `Next: AO-91 ${formatUtcTime(aos).slice(0, 5)}`;
  expect(await screen.findByText(label)).toBeInTheDocument();
});

it("shows none when nothing is queued", async () => {
  mount({ routes: { "/schedule": [scheduledPass({ status: "candidate" })] } });
  expect(await screen.findByText("Next: none")).toBeInTheDocument();
});

it("lists each decoder with its state dot and last value under a Decoders heading", async () => {
  mount({ decoders: [decoder("gr-satellites", "connected", "12 frames")] });
  expect(await screen.findByRole("heading", { name: "Decoders" })).toBeInTheDocument();
  const row = await rowOf("gr-satellites");
  expect(within(row).getByTitle("gr-satellites: connected")).toHaveAttribute(
    "data-state",
    "connected",
  );
  expect(within(row).getByText("12 frames")).toBeInTheDocument();
});

it("renders no Decoders heading when none is configured", async () => {
  mount({ devices: [radio("rot", "connected", ["rotator"])] });
  await rowOf("rot");
  expect(screen.queryByRole("heading", { name: "Decoders" })).toBeNull();
});
