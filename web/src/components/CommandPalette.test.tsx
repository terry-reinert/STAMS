import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeAll, expect, it, vi } from "vitest";

import { CommandPalette } from "@/components/CommandPalette";
import { StationProvider } from "@/store";
import { Station } from "@/pages/Station";
import {
  callsTo,
  fakeConnector,
  source,
  stubSnapshot,
  track,
  type Snapshot,
} from "@/test/fixtures";

beforeAll(() => {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
  Element.prototype.scrollIntoView = () => {};
});

afterEach(() => vi.unstubAllGlobals());

async function mount(snapshot: Snapshot = {}) {
  const fetchMock = stubSnapshot(snapshot);
  const connector = fakeConnector();
  const user = userEvent.setup();
  render(
    <MemoryRouter>
      <StationProvider connect={connector.connect}>
        <CommandPalette />
        <Routes>
          <Route path="/" element={<p>home</p>} />
          <Route path="/station" element={<Station />} />
        </Routes>
      </StationProvider>
    </MemoryRouter>,
  );
  await waitFor(() => expect(callsTo(fetchMock, "/api/v1/track")).toBe(1));
  await act(async () => {});
  await user.keyboard("{Control>}k{/Control}");
  return { fetchMock, user };
}

it("opens on Ctrl+K and navigates to a page", async () => {
  const { user } = await mount();
  await user.click(await screen.findByRole("option", { name: "Station" }));
  expect(await screen.findByRole("heading", { name: "Devices" })).toBeInTheDocument();
});

it("omits Stop tracking while idle", async () => {
  await mount();
  await screen.findByRole("option", { name: "Dashboard" });
  expect(screen.queryByRole("option", { name: "Stop tracking" })).not.toBeInTheDocument();
});

it("stops the track from the palette when tracking", async () => {
  const { fetchMock, user } = await mount({ track: track("tracking") });
  await user.click(await screen.findByRole("option", { name: "Stop tracking" }));
  expect(fetchMock).toHaveBeenCalledWith("/api/v1/track", { method: "DELETE" });
});

it("refreshes every known source", async () => {
  const { fetchMock, user } = await mount({ sources: [source("celestrak"), source("amsat")] });
  await user.click(await screen.findByRole("option", { name: "Refresh all sources" }));
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/sources/celestrak/refresh", {
      method: "POST",
    });
  });
  expect(fetchMock).toHaveBeenCalledWith("/api/v1/sources/amsat/refresh", { method: "POST" });
});
