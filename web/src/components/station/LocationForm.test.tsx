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

const stored = { name: "Home", latitude: 52.5, longitude: -1.9, elevation_m: 120 };

function mountStored(location: Record<string, unknown>) {
  const fetchMock = stubSnapshot({
    settings: { location, devices: [], roles: { preference: {} } } as unknown as Settings,
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <LocationForm />
    </StationProvider>,
  );
  return fetchMock;
}

it.each([
  ["latitude", "Latitude"],
  ["longitude", "Longitude"],
  ["elevation_m", "Elevation (m)"],
])("sends nothing and flags a stored %s that is not a number", async (key, label) => {
  const fetchMock = mountStored({ ...stored, [key]: "north" });
  await userEvent.click(await screen.findByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(screen.getByLabelText(label)).toHaveAccessibleDescription("must be a number"),
  );
  expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([]);
});

it("clears a guard error when the next save is valid", async () => {
  const fetchMock = mountStored({ ...stored, latitude: "north" });
  await userEvent.click(await screen.findByRole("button", { name: "Save" }));
  const latitude = screen.getByLabelText("Latitude");
  await waitFor(() => expect(latitude).toHaveAccessibleDescription("must be a number"));
  await userEvent.type(latitude, "10");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(bodiesPatched(fetchMock, "/api/v1/settings")).toHaveLength(1));
  expect(latitude).not.toHaveAccessibleDescription("must be a number");
});
