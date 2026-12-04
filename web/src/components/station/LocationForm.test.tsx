import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import type { Settings } from "@/api/types";
import { LocationForm } from "@/components/station/LocationForm";
import { StationProvider } from "@/store";
import { bodiesPatched, fakeConnector, stubSnapshot } from "@/test/fixtures";
import type { Snapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(posts: Snapshot["posts"] = {}) {
  const fetchMock = stubSnapshot({
    settings: { location: null, devices: [], roles: { preference: {} } } as unknown as Settings,
    posts,
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <LocationForm />
    </StationProvider>,
  );
  return fetchMock;
}

async function fill() {
  await userEvent.type(await screen.findByLabelText("Name"), "Home");
  await userEvent.type(screen.getByLabelText("Latitude"), "52.5");
  await userEvent.type(screen.getByLabelText("Longitude"), "-1.9");
  await userEvent.type(screen.getByLabelText("Elevation (m)"), "120");
}

it("patches the whole location", async () => {
  const fetchMock = mount();
  await fill();
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([
      { location: { name: "Home", latitude: 52.5, longitude: -1.9, elevation_m: 120 } },
    ]),
  );
});

it("places a 422 under the field it names", async () => {
  const detail = [{ field: "location.latitude", message: "must be within -90 and 90" }];
  mount({ "/settings": { status: 422, body: { detail } } });
  await fill();
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(screen.getByLabelText("Latitude")).toHaveAccessibleDescription(
      "must be within -90 and 90",
    ),
  );
});

it("sends nothing and shows the field error for a stored latitude that is not a number", async () => {
  const stored = { name: "Home", latitude: "north", longitude: -1.9, elevation_m: 120 };
  const fetchMock = stubSnapshot({
    settings: { location: stored, devices: [], roles: { preference: {} } } as unknown as Settings,
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <LocationForm />
    </StationProvider>,
  );
  await userEvent.click(await screen.findByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(screen.getByLabelText("Latitude")).toHaveAccessibleDescription("must be a number"),
  );
  expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([]);
});
