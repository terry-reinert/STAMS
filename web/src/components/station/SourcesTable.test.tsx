import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import type { Settings, SourceStatus } from "@/api/types";
import { SourcesTable } from "@/components/station/SourcesTable";
import { StationProvider } from "@/store";
import { bodiesPatched, fakeConnector, requestsWith, source, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const stationSettings = {
  location: null,
  devices: [],
  roles: { preference: {} },
  sources: [
    { name: "celestrak", enabled: true, settings: { group: "amateur" } },
    { name: "amsat", enabled: false, settings: {} },
  ],
} as unknown as Settings;

function mount(sources: SourceStatus[]) {
  const fetchMock = stubSnapshot({
    settings: stationSettings,
    sources,
    routes: {
      "/schema/drivers": { radios: {}, rotators: {} },
      "/schema/sources": {
        element_sources: { celestrak: { properties: { group: { type: "string" } } } },
        transponder_sources: {},
      },
    },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <SourcesTable />
    </StationProvider>,
  );
  return fetchMock;
}

it("shows a halted source in fault red and clears the halt", async () => {
  const fetchMock = mount([{ ...source("celestrak"), halted: true, message: "HTTP 403" }]);
  const status = await screen.findByText("halted: HTTP 403");
  expect(status).toHaveClass("text-fault");
  await userEvent.click(screen.getByRole("button", { name: "Clear halt" }));
  await waitFor(() =>
    expect(requestsWith(fetchMock, "POST", "/api/v1/sources/celestrak/clear")).toBe(1),
  );
});

it("offers Clear halt only for a halted source", async () => {
  mount([{ ...source("celestrak"), halted: true, message: "HTTP 403" }, source("amsat")]);
  await screen.findByText("halted: HTTP 403");
  expect(screen.getAllByRole("button", { name: "Clear halt" })).toHaveLength(1);
});

it("describes ok, error, and never-run sources", async () => {
  const twoHoursAgo = new Date(Date.now() - 2 * 3600 * 1000).toISOString();
  mount([
    { ...source("celestrak"), last_ok: twoHoursAgo },
    { ...source("amsat"), last_error: "timed out" },
  ]);
  expect(await screen.findByText("ok 2h ago")).toBeInTheDocument();
  expect(screen.getByText("error: timed out")).toBeInTheDocument();
});

it("says never run for a source without status", async () => {
  mount([]);
  expect(await screen.findAllByText("never run")).toHaveLength(2);
});

it("refreshes one source", async () => {
  const fetchMock = mount([source("celestrak"), source("amsat")]);
  const buttons = await screen.findAllByRole("button", { name: "Refresh" });
  await userEvent.click(buttons[1] as HTMLElement);
  await waitFor(() =>
    expect(requestsWith(fetchMock, "POST", "/api/v1/sources/amsat/refresh")).toBe(1),
  );
});

it("patches the full sources list with the flipped flag", async () => {
  const fetchMock = mount([source("celestrak"), source("amsat")]);
  const before = requestsWith(fetchMock, "GET", "/api/v1/settings");
  await userEvent.click(await screen.findByRole("switch", { name: "Enable amsat" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([
      {
        sources: [
          { name: "celestrak", enabled: true, settings: { group: "amateur" } },
          { name: "amsat", enabled: true, settings: {} },
        ],
      },
    ]),
  );
  await waitFor(() => expect(requestsWith(fetchMock, "GET", "/api/v1/settings")).toBe(before + 1));
});

it("saves an edited source setting through the full list", async () => {
  const fetchMock = mount([source("celestrak"), source("amsat")]);
  await userEvent.click((await screen.findAllByRole("button", { name: "Edit" }))[0] as HTMLElement);
  await userEvent.type(await screen.findByLabelText("Group"), "2");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([
      {
        sources: [
          { name: "celestrak", enabled: true, settings: { group: "amateur2" } },
          { name: "amsat", enabled: false, settings: {} },
        ],
      },
    ]),
  );
});

it("locks the switches while a patch is pending so a second toggle sends nothing", async () => {
  const fetchMock = mount([source("celestrak"), source("amsat")]);
  const answer = fetchMock.getMockImplementation() as (...args: unknown[]) => Promise<Response>;
  const held: { release?: () => void } = {};
  fetchMock.mockImplementation((path: string, init?: RequestInit) =>
    init?.method === "PATCH"
      ? new Promise<Response>((resolve) => {
          held.release = () => resolve(new Response(null, { status: 204 }));
        })
      : answer(path, init),
  );
  await userEvent.click(await screen.findByRole("switch", { name: "Enable amsat" }));
  await waitFor(() => expect(bodiesPatched(fetchMock, "/api/v1/settings")).toHaveLength(1));
  const other = screen.getByRole("switch", { name: "Enable celestrak" });
  expect(other).toHaveAttribute("aria-disabled", "true");
  await userEvent.click(other);
  expect(bodiesPatched(fetchMock, "/api/v1/settings")).toHaveLength(1);
  held.release?.();
  await waitFor(() =>
    expect(screen.getByRole("switch", { name: "Enable celestrak" })).not.toHaveAttribute(
      "aria-disabled",
      "true",
    ),
  );
});

it("shows each source's fetch interval", async () => {
  mount([
    { ...source("celestrak"), interval_s: 7200 },
    { ...source("amsat"), interval_s: 86400 },
  ]);
  expect(await screen.findByText("2h 00m")).toBeInTheDocument();
  expect(screen.getByText("24h 00m")).toBeInTheDocument();
});

it("shows the interval of a configured source that has never run", async () => {
  mount([{ ...source("celestrak"), interval_s: 7200 }]);
  expect((await screen.findAllByText("never run")).length).toBeGreaterThan(0);
  expect(screen.getByText("2h 00m")).toBeInTheDocument();
});

it("shows a dash where no configured source supplies an interval", async () => {
  mount([{ ...source("celestrak"), interval_s: null }]);
  await screen.findByText("celestrak");
  expect(screen.getByRole("columnheader", { name: "Interval" })).toBeInTheDocument();
  expect(screen.getAllByText("-")).toHaveLength(2);
});
