import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import App from "@/App";
import { fakeConnector, stubSnapshot } from "@/test/fixtures";

afterEach(() => vi.unstubAllGlobals());

it("renders the shell with the dashboard page", async () => {
  stubSnapshot();
  render(<App connect={fakeConnector().connect} />);
  expect(screen.getByRole("heading", { level: 1, name: "STAMS" })).toBeInTheDocument();
  expect(
    await screen.findByRole("heading", { level: 2, name: "UPCOMING PASSES · 24H" }),
  ).toBeInTheDocument();
});
