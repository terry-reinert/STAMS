import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import type { DecoderConfig, Settings } from "@/api/types";
import { DecoderDialog } from "@/components/station/DecoderDialog";
import { StationProvider } from "@/store";
import { bodiesPatched, fakeConnector, settings, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const existing: DecoderConfig = { name: "tnc", driver: "kiss_tcp", enabled: true, settings: {} };
const schemas = {
  kiss_tcp: { properties: { port: { type: "integer" } } },
  sim: { properties: {} },
};

const second: DecoderConfig = { name: "bench", driver: "kiss_tcp", enabled: false, settings: {} };

function mount(
  onClose = vi.fn(),
  editing?: DecoderConfig,
  posts?: Record<string, never>,
  stored: DecoderConfig[] = [existing],
) {
  const fetchMock = stubSnapshot({
    settings: { ...settings(null), decoders: stored } as Settings,
    routes: { "/schema/decoders": schemas },
    ...(posts === undefined ? {} : { posts }),
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <DecoderDialog decoder={editing} onClose={onClose} />
    </StationProvider>,
  );
  return fetchMock;
}

async function pickDriver(name: string) {
  await userEvent.click(await screen.findByRole("combobox", { name: "Driver" }));
  await userEvent.click(await screen.findByRole("option", { name }));
}

it("adds a new enabled entry with the chosen driver and settings", async () => {
  const onClose = vi.fn();
  const fetchMock = mount(onClose);
  await userEvent.type(await screen.findByLabelText("Name"), "radio-tnc");
  await pickDriver("kiss_tcp");
  await userEvent.type(await screen.findByLabelText("Port"), "8001");
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([
      {
        decoders: [
          existing,
          { name: "radio-tnc", driver: "kiss_tcp", enabled: true, settings: { port: 8001 } },
        ],
      },
    ]),
  );
  await waitFor(() => expect(onClose).toHaveBeenCalled());
});

it("refuses a name another decoder already has", async () => {
  const fetchMock = mount();
  await userEvent.type(await screen.findByLabelText("Name"), "tnc");
  await pickDriver("sim");
  expect(screen.getByText("A decoder named tnc already exists")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Add" })).toBeDisabled();
  expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([]);
});

it("keeps the entry's own name when editing it", async () => {
  mount(vi.fn(), existing);
  expect(await screen.findByLabelText("Name")).toHaveValue("tnc");
  expect(screen.queryByText(/already exists/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
});

it("places a 422 on a settings field under that field and keeps the dialog open", async () => {
  const detail = [{ field: "decoders[0].settings.port", message: "must be below 65536" }];
  const onClose = vi.fn();
  mount(onClose, existing, { "/settings": { status: 422, body: { detail } } } as never);
  await userEvent.type(await screen.findByLabelText("Port"), "99999");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("must be below 65536")).toBeInTheDocument();
  expect(onClose).not.toHaveBeenCalled();
});

it("places a 422 on the name under the name field", async () => {
  const detail = [{ field: "decoders[0].name", message: "must not be empty" }];
  mount(vi.fn(), existing, { "/settings": { status: 422, body: { detail } } } as never);
  await userEvent.type(await screen.findByLabelText("Port"), "1");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("must not be empty")).toBeInTheDocument();
});

it("places a 422 for the second entry when editing it", async () => {
  const detail = [
    { field: "decoders[1].settings.port", message: "port in use" },
    { field: "decoders[0].settings.port", message: "wrong entry" },
  ];
  mount(vi.fn(), second, { "/settings": { status: 422, body: { detail } } } as never, [
    existing,
    second,
  ]);
  await userEvent.type(await screen.findByLabelText("Port"), "1");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("port in use")).toBeInTheDocument();
  expect(screen.getByLabelText("Port")).toHaveAccessibleDescription("port in use");
});

it("places a 422 for an added entry at the end of the list", async () => {
  const detail = [{ field: "decoders[1].settings.port", message: "port in use" }];
  mount(vi.fn(), undefined, { "/settings": { status: 422, body: { detail } } } as never);
  await userEvent.type(await screen.findByLabelText("Name"), "new");
  await pickDriver("kiss_tcp");
  await userEvent.type(await screen.findByLabelText("Port"), "1");
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  expect(await screen.findByText("port in use")).toBeInTheDocument();
});
