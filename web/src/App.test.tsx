import { render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import App from "@/App";
import { fakeConnector, stubSnapshot } from "@/test/fixtures";

afterEach(() => vi.unstubAllGlobals());

it("renders the shell with the dashboard page", async () => {
  stubSnapshot();
  render(<App connect={fakeConnector().connect} />);
  expect(screen.getByRole("heading", { level: 1, name: "STAMS" })).toBeInTheDocument();
  expect(
    await screen.findByRole("heading", { level: 2, name: "UPCOMING PASSES · 24H · UTC" }),
  ).toBeInTheDocument();
});

it("shows a not-found page with links to the four pages at an unknown path", async () => {
  stubSnapshot();
  window.history.pushState({}, "", "/satellites/25544");
  render(<App connect={fakeConnector().connect} />);
  expect(
    await screen.findByRole("heading", { level: 2, name: "PAGE NOT FOUND" }),
  ).toBeInTheDocument();
  const main = within(screen.getByRole("main"));
  for (const label of ["Dashboard", "Station", "Satellites", "Log"]) {
    expect(main.getByRole("link", { name: label })).toBeInTheDocument();
  }
  window.history.pushState({}, "", "/");
});
