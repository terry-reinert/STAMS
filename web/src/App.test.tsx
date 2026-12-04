import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import App from "@/App";

it("shows the wordmark", () => {
  render(<App />);
  expect(screen.getByRole("heading", { name: "STAMS" })).toBeInTheDocument();
});
