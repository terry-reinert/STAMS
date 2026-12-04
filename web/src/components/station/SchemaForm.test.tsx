import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import { SchemaForm } from "@/components/station/SchemaForm";
import type { JsonSchema } from "@/lib/schema";
import fixture from "@/lib/schema.fixture.json";

const hamlib = fixture.hamlib_net as JsonSchema;

function mount(value: Record<string, unknown>, errors: Record<string, string> = {}) {
  const onChange = vi.fn();
  render(<SchemaForm schema={hamlib} value={value} onChange={onChange} errors={errors} />);
  return onChange;
}

it("calls onChange with the updated object when typing", async () => {
  const onChange = mount({ port: 4532 });
  await userEvent.type(screen.getByLabelText("Host"), "r");
  expect(onChange).toHaveBeenLastCalledWith({ port: 4532, host: "r" });
});

it("sends numbers for numeric fields and drops a cleared one", async () => {
  const onChange = mount({ port: 4 });
  await userEvent.type(screen.getByLabelText("Port"), "5");
  expect(onChange).toHaveBeenLastCalledWith({ port: 45 });
  await userEvent.clear(screen.getByLabelText("Port"));
  expect(onChange).toHaveBeenLastCalledWith({});
});

it("toggles a boolean field", async () => {
  const onChange = mount({});
  await userEvent.click(screen.getByRole("switch", { name: "Full Duplex" }));
  expect(onChange).toHaveBeenLastCalledWith({ full_duplex: true });
});

it("picks an enum option", async () => {
  const onChange = mount({});
  await userEvent.click(screen.getByRole("combobox", { name: "Profile" }));
  await userEvent.click(await screen.findByRole("option", { name: "gqrx" }));
  expect(onChange).toHaveBeenLastCalledWith({ profile: "gqrx" });
});

it("shows invalid JSON without calling onChange", async () => {
  const onChange = mount({});
  await userEvent.click(screen.getByLabelText("Coverage Mhz"));
  await userEvent.paste("[[1, 2]");
  expect(screen.getByText("invalid JSON")).toBeInTheDocument();
  expect(onChange).not.toHaveBeenCalled();
});

it("sends parsed JSON once it is valid", async () => {
  const onChange = mount({});
  await userEvent.click(screen.getByLabelText("Coverage Mhz"));
  await userEvent.paste("[[1, 2]]");
  expect(onChange).toHaveBeenLastCalledWith({ coverage_mhz: [[1, 2]] });
  expect(screen.queryByText("invalid JSON")).not.toBeInTheDocument();
});

it("shows an error under the field it names", () => {
  mount({}, { port: "must be 1-65535" });
  expect(screen.getByLabelText("Port")).toHaveAccessibleDescription("must be 1-65535");
});

it("toggles a switch from its label", async () => {
  const onChange = mount({});
  await userEvent.click(screen.getByText("Full Duplex", { selector: "label" }));
  expect(onChange).toHaveBeenLastCalledWith({ full_duplex: true });
});

it("points the label of an enum at its select", () => {
  mount({});
  const label = screen.getByText("Profile", { selector: "label" }) as HTMLLabelElement;
  expect(label.control).toBe(screen.getByRole("combobox", { name: "Profile" }));
});

it("describes a switch and an enum by their errors", () => {
  mount({}, { full_duplex: "not allowed", profile: "unknown profile" });
  expect(screen.getByRole("switch", { name: "Full Duplex" })).toHaveAccessibleDescription(
    "not allowed",
  );
  expect(screen.getByRole("combobox", { name: "Profile" })).toHaveAccessibleDescription(
    "unknown profile",
  );
});
