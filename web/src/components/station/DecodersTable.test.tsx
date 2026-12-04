import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import type { Settings } from "@/api/types";
import { DecodersTable } from "@/components/station/DecodersTable";
import { StationProvider } from "@/store";
import {
  bodiesPatched,
  decoder,
  fakeConnector,
  requestsWith,
  settings,
  stubSnapshot,
} from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const stored = [
  { name: "tnc", driver: "kiss_tcp", enabled: true, settings: { port: 8001 } },
  { name: "bench", driver: "sim", enabled: false, settings: {} },
];

function mount(posts?: Record<string, { status: number; body: unknown }>) {
  const fetchMock = stubSnapshot({
    settings: { ...settings(null), decoders: stored } as Settings,
    decoders: [decoder("tnc", "connected", "12 frames"), decoder("bench", "faulted")],
    ...(posts === undefined ? {} : { posts }),
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <DecodersTable />
    </StationProvider>,
  );
  return fetchMock;
}

it("lists each decoder with its driver, switch, and status", async () => {
  mount();
  expect(await screen.findByText("tnc")).toBeInTheDocument();
  expect(screen.getByText("kiss_tcp")).toBeInTheDocument();
  expect(screen.getByText("connected · 12 frames")).toBeInTheDocument();
  expect(screen.getByText("faulted")).toHaveClass("text-fault");
  expect(screen.getByRole("switch", { name: "Enable tnc" })).toBeChecked();
  expect(screen.getByRole("switch", { name: "Enable bench" })).not.toBeChecked();
});

it("patches the whole decoders list with the flipped flag", async () => {
  const fetchMock = mount();
  await userEvent.click(await screen.findByRole("switch", { name: "Enable bench" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([
      { decoders: [stored[0], { ...stored[1], enabled: true }] },
    ]),
  );
});

it("removes a decoder by patching the list without it", async () => {
  const fetchMock = mount();
  await screen.findByText("tnc");
  await userEvent.click(screen.getAllByRole("button", { name: "Remove" })[0] as HTMLElement);
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([{ decoders: [stored[1]] }]),
  );
});

it("posts a test for one decoder", async () => {
  const fetchMock = mount({
    "/decoders/bench/test": { status: 200, body: decoder("bench", "connected") },
  });
  await screen.findByText("tnc");
  await userEvent.click(screen.getAllByRole("button", { name: "Test" })[1] as HTMLElement);
  await waitFor(() =>
    expect(requestsWith(fetchMock, "POST", "/api/v1/decoders/bench/test")).toBe(1),
  );
});

it("opens the add dialog from the add button", async () => {
  mount();
  await userEvent.click(await screen.findByRole("button", { name: "+ Add decoder" }));
  expect(await screen.findByText("Add decoder")).toBeInTheDocument();
});
