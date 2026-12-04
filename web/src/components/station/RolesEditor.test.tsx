import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import type { DeviceOut, Role, Settings } from "@/api/types";
import { RolesEditor } from "@/components/station/RolesEditor";
import { StationProvider } from "@/store";
import { bodiesPut, callsTo, device, fakeConnector, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function radio(name: string, roles: Role[]): DeviceOut {
  const out = device(name, "connected");
  return { ...out, config: { ...out.config, roles } };
}

function mount() {
  const settings = {
    location: null,
    devices: [],
    roles: { preference: { downlink: ["a", "b"] } },
  } as unknown as Settings;
  const fetchMock = stubSnapshot({
    settings,
    devices: [
      radio("a", ["downlink"]),
      radio("b", ["downlink"]),
      radio("c", ["downlink", "uplink"]),
    ],
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <RolesEditor />
    </StationProvider>,
  );
  return fetchMock;
}

const ROLES_URL = "/api/v1/roles";

it("moves a device down and saves every role", async () => {
  const fetchMock = mount();
  const before = callsTo(fetchMock, "/api/v1/settings");
  await userEvent.click(await screen.findByRole("button", { name: "Move a down in downlink" }));
  await waitFor(() =>
    expect(bodiesPut(fetchMock, ROLES_URL)).toEqual([
      { preference: { uplink: [], downlink: ["b", "a"], rotator: [] } },
    ]),
  );
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/settings")).toBe(before + 1));
});

it("moves a device up", async () => {
  const fetchMock = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Move b up in downlink" }));
  await waitFor(() =>
    expect(bodiesPut(fetchMock, ROLES_URL)).toEqual([
      { preference: { uplink: [], downlink: ["b", "a"], rotator: [] } },
    ]),
  );
});

it("removes a device", async () => {
  const fetchMock = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Remove a from downlink" }));
  await waitFor(() =>
    expect(bodiesPut(fetchMock, ROLES_URL)).toEqual([
      { preference: { uplink: [], downlink: ["b"], rotator: [] } },
    ]),
  );
});

it("offers only devices holding the role and not yet listed", async () => {
  const fetchMock = mount();
  await screen.findByRole("button", { name: "Remove a from downlink" });
  await userEvent.click(screen.getByRole("combobox", { name: "Add downlink device" }));
  expect(await screen.findAllByRole("option")).toHaveLength(1);
  await userEvent.click(screen.getByRole("option", { name: "c" }));
  await waitFor(() =>
    expect(bodiesPut(fetchMock, ROLES_URL)).toEqual([
      { preference: { uplink: [], downlink: ["a", "b", "c"], rotator: [] } },
    ]),
  );
});

it("disables moves past either end", async () => {
  mount();
  expect(await screen.findByRole("button", { name: "Move a up in downlink" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Move b down in downlink" })).toBeDisabled();
});

it("sends nothing from a second click while a save is in flight", async () => {
  const fetchMock = mount();
  const answer = fetchMock.getMockImplementation() as (...args: unknown[]) => Promise<Response>;
  fetchMock.mockImplementation((path: string, init?: RequestInit) =>
    init?.method === "PUT" ? new Promise<Response>(() => {}) : answer(path, init),
  );
  await userEvent.click(await screen.findByRole("button", { name: "Move a down in downlink" }));
  await waitFor(() => expect(bodiesPut(fetchMock, ROLES_URL)).toHaveLength(1));
  await userEvent.click(screen.getByRole("button", { name: "Remove b from downlink" }));
  expect(screen.getByRole("button", { name: "Remove b from downlink" })).toBeDisabled();
  expect(bodiesPut(fetchMock, ROLES_URL)).toHaveLength(1);
});

it("locks every role until the settings have loaded", async () => {
  const fetchMock = stubSnapshot({ devices: [radio("a", ["downlink"])] });
  const answer = fetchMock.getMockImplementation() as (...args: unknown[]) => Promise<Response>;
  fetchMock.mockImplementation((path: string, init?: RequestInit) =>
    path === "/api/v1/settings" ? new Promise<Response>(() => {}) : answer(path, init),
  );
  render(
    <StationProvider connect={fakeConnector().connect}>
      <RolesEditor />
    </StationProvider>,
  );
  await screen.findByRole("combobox", { name: "Add uplink device" });
  for (const combobox of screen.getAllByRole("combobox")) {
    expect(combobox).toBeDisabled();
  }
  expect(screen.getAllByRole("combobox")).toHaveLength(3);
  expect(bodiesPut(fetchMock, ROLES_URL)).toEqual([]);
});
