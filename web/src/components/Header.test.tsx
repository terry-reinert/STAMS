import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";

import { Header } from "@/components/Header";
import { StationProvider } from "@/store";
import { device, fakeConnector, settings, stubSnapshot, type Snapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

async function mount(snapshot: Snapshot, connected = true) {
  stubSnapshot(snapshot);
  const connector = fakeConnector();
  render(
    <MemoryRouter>
      <StationProvider connect={connector.connect}>
        <Header />
      </StationProvider>
    </MemoryRouter>,
  );
  if (connected) {
    await act(async () => connector.options().onStatus("connected"));
  }
}

it("renders one dot per device with its state", async () => {
  await mount({
    devices: [device("rig", "connected"), device("rot", "faulted"), device("sdr", "connecting")],
  });
  expect(await screen.findByTitle("rig: connected")).toHaveAttribute("data-state", "connected");
  expect(screen.getByTitle("rot: faulted")).toHaveAttribute("data-state", "faulted");
  expect(screen.getByTitle("sdr: connecting")).toHaveAttribute("data-state", "connecting");
});

it("shows LINK LOST until the socket connects", async () => {
  await mount({}, false);
  expect(screen.getByText("LINK LOST")).toBeInTheDocument();
});

it("hides LINK LOST once connected", async () => {
  await mount({});
  expect(screen.queryByText("LINK LOST")).not.toBeInTheDocument();
});

it("shows the location name", async () => {
  await mount({ settings: settings("Home") });
  expect(await screen.findByText("Home")).toBeInTheDocument();
});

it("shows location unset without a location", async () => {
  await mount({});
  expect(await screen.findByText("location unset")).toBeInTheDocument();
});

it("shows the wordmark and navigation links", async () => {
  await mount({});
  expect(screen.getByRole("heading", { level: 1, name: "STAMS" })).toBeInTheDocument();
  for (const name of ["Dashboard", "Station", "Satellites", "Log"]) {
    expect(screen.getByRole("link", { name })).toBeInTheDocument();
  }
});

it("shows a UTC clock that advances each second", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(new Date("2026-12-03T12:34:56Z"));
  await mount({});
  expect(screen.getByText("12:34:56 UTC")).toBeInTheDocument();
  act(() => vi.advanceTimersByTime(1000));
  expect(screen.getByText("12:34:57 UTC")).toBeInTheDocument();
});
