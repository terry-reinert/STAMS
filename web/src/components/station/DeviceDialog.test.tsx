import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";

import type { DeviceConfig, Settings } from "@/api/types";
import { DeviceDialog } from "@/components/station/DeviceDialog";
import fixture from "@/lib/schema.fixture.json";
import { StationProvider } from "@/store";
import { bodiesPatched, bodiesPosted, fakeConnector, stubSnapshot } from "@/test/fixtures";
import type { Snapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const existing: DeviceConfig = {
  name: "radio",
  driver: "hamlib_net",
  settings: { host: "a", port: 4533 },
  roles: ["downlink"],
  coverage: null,
  az_offset_deg: 0,
  el_offset_deg: 0,
};

const stationSettings = {
  location: null,
  devices: [existing],
  roles: { preference: {} },
} as unknown as Settings;

function mount(device?: DeviceConfig, posts: Snapshot["posts"] = {}) {
  const fetchMock = stubSnapshot({
    settings: stationSettings,
    routes: {
      "/schema/drivers": { radios: fixture, rotators: { sim: { properties: {} } } },
      "/schema/sources": { element_sources: {}, transponder_sources: {} },
    },
    posts,
  });
  const onClose = vi.fn();
  render(
    <StationProvider connect={fakeConnector().connect}>
      {device === undefined ? (
        <DeviceDialog onClose={onClose} />
      ) : (
        <DeviceDialog device={device} onClose={onClose} />
      )}
    </StationProvider>,
  );
  return { fetchMock, onClose };
}

async function fillNewRadio() {
  await userEvent.type(screen.getByLabelText("Name"), "rig");
  await userEvent.click(screen.getByRole("combobox", { name: "Driver" }));
  await userEvent.click(await screen.findByRole("option", { name: "hamlib_net" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "downlink" }));
  await userEvent.type(await screen.findByLabelText("Host"), "shack");
}

it("posts the full device config when creating", async () => {
  const { fetchMock, onClose } = mount();
  await fillNewRadio();
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(bodiesPosted(fetchMock, "/api/v1/devices")).toEqual([
    {
      name: "rig",
      driver: "hamlib_net",
      settings: { host: "shack" },
      roles: ["downlink"],
      coverage: null,
      az_offset_deg: 0,
      el_offset_deg: 0,
    },
  ]);
});

it("offers only the rotator role and offsets for a rotator driver", async () => {
  const { fetchMock } = mount();
  await userEvent.type(screen.getByLabelText("Name"), "rot");
  await userEvent.click(screen.getByRole("combobox", { name: "Driver" }));
  const options = await screen.findAllByRole("option", { name: "sim" });
  await userEvent.click(options[1] as HTMLElement);
  expect(screen.queryByRole("checkbox", { name: "downlink" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("checkbox", { name: "rotator" }));
  await userEvent.clear(screen.getByLabelText("Azimuth offset"));
  await userEvent.type(screen.getByLabelText("Azimuth offset"), "-4");
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() =>
    expect(bodiesPosted(fetchMock, "/api/v1/devices")).toEqual([
      {
        name: "rot",
        driver: "sim",
        settings: {},
        roles: ["rotator"],
        coverage: null,
        az_offset_deg: -4,
        el_offset_deg: 0,
      },
    ]),
  );
});

it("puts a 422 message under the field it names and nowhere else", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  const detail = [{ field: "body.settings.port", message: "must be 1-65535" }];
  const { onClose } = mount(undefined, { "/devices": { status: 422, body: { detail } } });
  await fillNewRadio();
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() =>
    expect(screen.getByLabelText("Port")).toHaveAccessibleDescription("must be 1-65535"),
  );
  expect(screen.getAllByText("must be 1-65535")).toHaveLength(1);
  expect(error).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
});

it("places a settings error reported against the device list", async () => {
  const detail = [
    { field: "devices[1].settings.port", message: "must be 1-65535" },
    { field: "devices[1].name", message: "must be unique" },
  ];
  mount(undefined, { "/devices": { status: 422, body: { detail } } });
  await fillNewRadio();
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() =>
    expect(screen.getByLabelText("Port")).toHaveAccessibleDescription("must be 1-65535"),
  );
  expect(screen.getByLabelText("Name")).toHaveAccessibleDescription("must be unique");
});

it("toasts a refusal that names no field and keeps the dialog open", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  const { onClose } = mount(undefined, {
    "/devices": { status: 409, body: { detail: "device 'rig' already exists" } },
  });
  await fillNewRadio();
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() => expect(error).toHaveBeenCalledWith("device 'rig' already exists"));
  expect(onClose).not.toHaveBeenCalled();
});

it("patches only the changed fields when editing", async () => {
  const { fetchMock, onClose } = mount(existing);
  await userEvent.type(await screen.findByLabelText("Host"), "b");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(bodiesPatched(fetchMock, "/api/v1/devices/radio")).toEqual([
    { settings: { host: "ab", port: 4533 } },
  ]);
});

it("sends the default for a setting cleared while editing", async () => {
  const { fetchMock } = mount(existing);
  await userEvent.clear(await screen.findByLabelText("Port"));
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/devices/radio")).toEqual([
      { settings: { host: "a", port: null } },
    ]),
  );
});

it("closes without a request when nothing changed", async () => {
  const { fetchMock, onClose } = mount(existing);
  await screen.findByLabelText("Host");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(onClose).toHaveBeenCalled();
  expect(bodiesPatched(fetchMock, "/api/v1/devices/radio")).toEqual([]);
});

it("disables Save while a JSON field holds text that does not parse", async () => {
  mount(existing);
  const coverage = await screen.findByLabelText("Coverage Mhz");
  await userEvent.type(coverage, "{{");
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  await userEvent.clear(coverage);
  expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
});
