import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { Satellites } from "@/pages/Satellites";
import { StationProvider } from "@/store";
import { bodiesPatched, callsTo, fakeConnector, satellite, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("diffs against the last saved config after the satellite leaves the filtered list", async () => {
  const iss = satellite(25544, "ISS");
  const saved = { ...iss, config: { ...iss.config, priority: 5 } };
  const fetchMock = stubSnapshot({
    routes: {
      "/satellites": [iss],
      "/satellites?query=zzz&enabled_only=false": [],
    },
    posts: { "/satellites/25544": { status: 200, body: saved } },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <Satellites />
    </StationProvider>,
  );
  await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
  await userEvent.type(screen.getByRole("searchbox", { name: "Search satellites" }), "zzz");
  await waitFor(() =>
    expect(callsTo(fetchMock, "/api/v1/satellites?query=zzz&enabled_only=false")).toBe(1),
  );
  await waitFor(() => expect(screen.queryByRole("checkbox", { name: "Enable ISS" })).toBeNull());

  const priority = screen.getByLabelText("Priority");
  await userEvent.clear(priority);
  await userEvent.type(priority, "5");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")).toHaveLength(1));
  await userEvent.clear(priority);
  await userEvent.type(priority, "0");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")).toHaveLength(2));
  expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")[1]).toEqual({
    priority: 0,
    transponders: [],
  });
});
