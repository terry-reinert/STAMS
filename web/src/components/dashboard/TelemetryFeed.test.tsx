import { render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { TelemetryFeed } from "@/components/dashboard/TelemetryFeed";
import { StationProvider } from "@/store";
import { fakeConnector, frame, satellite, stubSnapshot, track } from "@/test/fixtures";
import type { Snapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(snapshot: Snapshot) {
  stubSnapshot(snapshot);
  render(
    <StationProvider connect={fakeConnector().connect}>
      <TelemetryFeed />
    </StationProvider>,
  );
}

it("lists frames newest first with time, satellite name, decoder, bytes, and hex", async () => {
  mount({
    routes: {
      "/satellites": [satellite(25544, "ISS")],
      "/telemetry?limit=50": [
        frame(2, {
          received_at: "2026-12-03T12:16:05Z",
          source: "dec-b",
          length: 2,
          raw_hex: "abcd",
        }),
        frame(1, { norad_id: 99999 }),
      ],
    },
  });
  await screen.findByText("12:16:05");
  const rows = screen.getAllByRole("row");
  const first = within(rows[1] as HTMLElement).getAllByRole("cell");
  expect(first.map((cell) => cell.textContent)).toEqual(["12:16:05", "ISS", "dec-b", "2", "ab cd"]);
  expect(first[3]).toHaveClass("num");
  expect(first[0]).toHaveClass("num");
  expect(within(rows[2] as HTMLElement).getByText("99999")).toBeInTheDocument();
  expect(screen.getByText("latest frames")).toBeInTheDocument();
});

it("previews 32 bytes and keeps the full hex in the title", async () => {
  const hex = "0a".repeat(40);
  mount({ routes: { "/telemetry?limit=50": [frame(1, { raw_hex: hex, length: 40 })] } });
  const cell = await screen.findByTitle(hex);
  expect(cell.textContent).toBe(`${Array(32).fill("0a").join(" ")} …`);
});

it("shows the tracked satellite in the subtitle while tracking", async () => {
  mount({
    track: { ...track("tracking"), name: "ISS", pass_id: 3 },
    routes: { "/telemetry?limit=200&pass_id=3": [] },
  });
  expect(await screen.findByText("live · ISS")).toBeInTheDocument();
});

it("shows an empty state", async () => {
  mount({ routes: { "/telemetry?limit=50": [] } });
  expect(await screen.findByText("No frames yet")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Telemetry" })).toBeInTheDocument();
});
