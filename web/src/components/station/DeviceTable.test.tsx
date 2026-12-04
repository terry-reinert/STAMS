import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";

import { DeviceTable } from "@/components/station/DeviceTable";
import { StationProvider } from "@/store";
import {
  device,
  fakeConnector,
  holdRequests,
  requestsWith,
  rotator,
  stubSnapshot,
} from "@/test/fixtures";
import type { Snapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(posts: Snapshot["posts"] = {}) {
  const faulted = device("radio", "faulted");
  faulted.health.message = "connection refused";
  const fetchMock = stubSnapshot({ devices: [faulted, rotator("rot", "connected")], posts });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <DeviceTable />
    </StationProvider>,
  );
  return fetchMock;
}

it("lists each device with its connection message", async () => {
  mount();
  expect(await screen.findByText("connection refused")).toBeInTheDocument();
  expect(screen.getByText("rot")).toBeInTheDocument();
});

it("toasts the health a test returns and refreshes", async () => {
  const message = vi.spyOn(toast, "message").mockReturnValue("id");
  const health = { state: "connected", message: "ok", since: "", last_value: null };
  const fetchMock = mount({ "/devices/radio/test": { status: 200, body: health } });
  await screen.findByText("connection refused");
  const before = requestsWith(fetchMock, "GET", "/api/v1/devices");
  await userEvent.click(screen.getAllByRole("button", { name: "Test" })[0] as HTMLElement);
  await waitFor(() => expect(message).toHaveBeenCalledWith("radio: connected ok"));
  await waitFor(() => expect(requestsWith(fetchMock, "GET", "/api/v1/devices")).toBe(before + 1));
});

it("toasts a failed test", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  mount({ "/devices/radio/test": { status: 404, body: { detail: "no device 'radio'" } } });
  await screen.findByText("connection refused");
  await userEvent.click(screen.getAllByRole("button", { name: "Test" })[0] as HTMLElement);
  await waitFor(() => expect(error).toHaveBeenCalledWith("no device 'radio'"));
});

it("deletes a device only after the confirm", async () => {
  const fetchMock = mount();
  await screen.findByText("rot");
  await userEvent.click(screen.getAllByRole("button", { name: "Delete" })[1] as HTMLElement);
  expect(requestsWith(fetchMock, "DELETE", "/api/v1/devices/rot")).toBe(0);
  const confirm = await screen.findByRole("alertdialog");
  await userEvent.click(within(confirm).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(requestsWith(fetchMock, "DELETE", "/api/v1/devices/rot")).toBe(1));
});

it("keeps the device when the confirm is cancelled", async () => {
  const fetchMock = mount();
  await screen.findByText("rot");
  await userEvent.click(screen.getAllByRole("button", { name: "Delete" })[1] as HTMLElement);
  const confirm = await screen.findByRole("alertdialog");
  await userEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  expect(requestsWith(fetchMock, "DELETE", "/api/v1/devices/rot")).toBe(0);
});

it("opens the add dialog", async () => {
  stubSnapshot({
    routes: { "/schema/drivers": { radios: {}, rotators: {} }, "/schema/sources": {} },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <DeviceTable />
    </StationProvider>,
  );
  await userEvent.click(screen.getByRole("button", { name: "+ Add device" }));
  expect(await screen.findByRole("dialog", { name: "Add device" })).toBeInTheDocument();
});

it("sends one request when Test is clicked during a pending request", async () => {
  const fetchMock = mount();
  const release = holdRequests(fetchMock, "POST");
  await screen.findByText("connection refused");
  const test = screen.getAllByRole("button", { name: "Test" })[0] as HTMLElement;
  await userEvent.click(test);
  expect(test).toBeDisabled();
  await userEvent.click(test);
  expect(requestsWith(fetchMock, "POST", "/api/v1/devices/radio/test")).toBe(1);
  release();
  await waitFor(() => expect(test).toBeEnabled());
});
