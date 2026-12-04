import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";

import type { Settings } from "@/api/types";
import { ServerForm } from "@/components/station/ServerForm";
import { StationProvider } from "@/store";
import { bodiesPatched, fakeConnector, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const stationSettings = {
  location: null,
  server: { bind: "127.0.0.1:8080" },
  tick_rate_hz: 2,
  doppler: { tuning: "full", master_dial: "downlink" },
  scheduler: { horizon_hours: 48 },
} as unknown as Settings;

function mount() {
  const fetchMock = stubSnapshot({ settings: stationSettings });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <ServerForm />
    </StationProvider>,
  );
  return fetchMock;
}

it("sends only the changed keys in one patch", async () => {
  const fetchMock = mount();
  const rate = await screen.findByLabelText("Tick rate (Hz)");
  await userEvent.clear(rate);
  await userEvent.type(rate, "5");
  await userEvent.click(screen.getByRole("combobox", { name: "Tuning" }));
  await userEvent.click(await screen.findByRole("option", { name: "off" }));
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([
      { tick_rate_hz: 5, doppler: { tuning: "off" } },
    ]),
  );
});

it("keeps Save disabled until something changes", async () => {
  mount();
  await screen.findByLabelText("Bind address");
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
});

it("warns that a non-loopback bind needs a restart and has no authentication", async () => {
  mount();
  const bind = await screen.findByLabelText("Bind address");
  expect(bind).toHaveAccessibleDescription(/restart.*no authentication/);
});

it("shows a field error next to its field and toasts one that matches none", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  const detail = [
    { field: "tick_rate_hz", message: "must be at most 10" },
    { field: "body.nonsense", message: "unknown setting" },
  ];
  stubSnapshot({
    settings: stationSettings,
    posts: { "/settings": { status: 422, body: { detail } } },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <ServerForm />
    </StationProvider>,
  );
  const rate = await screen.findByLabelText("Tick rate (Hz)");
  await userEvent.clear(rate);
  await userEvent.type(rate, "50");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("must be at most 10")).toBeInTheDocument();
  await waitFor(() => expect(error).toHaveBeenCalledWith("body.nonsense: unknown setting"));
});

it("points each select label at its select", async () => {
  mount();
  const tuning = await screen.findByRole("combobox", { name: "Tuning" });
  const dial = screen.getByRole("combobox", { name: "Master dial" });
  const tuningLabel = screen.getByText("Tuning", { selector: "label" }) as HTMLLabelElement;
  const dialLabel = screen.getByText("Master dial", { selector: "label" }) as HTMLLabelElement;
  expect(tuningLabel.control).toBe(tuning);
  expect(dialLabel.control).toBe(dial);
});

it("describes a select by its field error", async () => {
  const detail = [
    { field: "doppler.tuning", message: "unsupported tuning" },
    { field: "doppler.master_dial", message: "unsupported dial" },
  ];
  stubSnapshot({
    settings: stationSettings,
    posts: { "/settings": { status: 422, body: { detail } } },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <ServerForm />
    </StationProvider>,
  );
  await userEvent.click(await screen.findByRole("combobox", { name: "Tuning" }));
  await userEvent.click(await screen.findByRole("option", { name: "off" }));
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("combobox", { name: "Tuning" })).toHaveAccessibleDescription(
    "unsupported tuning",
  );
  expect(screen.getByRole("combobox", { name: "Master dial" })).toHaveAccessibleDescription(
    "unsupported dial",
  );
});

function mountStored(change: Record<string, unknown>) {
  const fetchMock = stubSnapshot({
    settings: { ...stationSettings, ...change } as unknown as Settings,
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <ServerForm />
    </StationProvider>,
  );
  return fetchMock;
}

it.each([
  ["tick rate", { tick_rate_hz: "fast" }, "Tick rate (Hz)"],
  ["scheduler horizon", { scheduler: { horizon_hours: "long" } }, "Scheduler horizon (hours)"],
])("sends nothing and flags a stored %s that is not a number", async (_name, change, label) => {
  const fetchMock = mountStored(change);
  await userEvent.click(await screen.findByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(screen.getByLabelText(label)).toHaveAccessibleDescription("must be a number"),
  );
  expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([]);
});

it("clears a guard error when the next save is valid", async () => {
  const fetchMock = mountStored({ tick_rate_hz: "fast" });
  await userEvent.click(await screen.findByRole("button", { name: "Save" }));
  const rate = screen.getByLabelText("Tick rate (Hz)");
  await waitFor(() => expect(rate).toHaveAccessibleDescription("must be a number"));
  await userEvent.type(rate, "5");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(bodiesPatched(fetchMock, "/api/v1/settings")).toHaveLength(1));
  expect(rate).not.toHaveAccessibleDescription("must be a number");
});

it("shows a field error next to its field and toasts one that matches none", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  const detail = [
    { field: "tick_rate_hz", message: "must be at most 10" },
    { field: "body.nonsense", message: "unknown setting" },
  ];
  stubSnapshot({
    settings: stationSettings,
    posts: { "/settings": { status: 422, body: { detail } } },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <ServerForm />
    </StationProvider>,
  );
  const rate = await screen.findByLabelText("Tick rate (Hz)");
  await userEvent.clear(rate);
  await userEvent.type(rate, "50");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("must be at most 10")).toBeInTheDocument();
  await waitFor(() => expect(error).toHaveBeenCalledWith("body.nonsense: unknown setting"));
});

it("points each select label at its select", async () => {
  mount();
  const tuning = await screen.findByRole("combobox", { name: "Tuning" });
  const dial = screen.getByRole("combobox", { name: "Master dial" });
  const tuningLabel = screen.getByText("Tuning", { selector: "label" }) as HTMLLabelElement;
  const dialLabel = screen.getByText("Master dial", { selector: "label" }) as HTMLLabelElement;
  expect(tuningLabel.control).toBe(tuning);
  expect(dialLabel.control).toBe(dial);
});

it("describes a select by its field error", async () => {
  const detail = [
    { field: "doppler.tuning", message: "unsupported tuning" },
    { field: "doppler.master_dial", message: "unsupported dial" },
  ];
  stubSnapshot({
    settings: stationSettings,
    posts: { "/settings": { status: 422, body: { detail } } },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <ServerForm />
    </StationProvider>,
  );
  await userEvent.click(await screen.findByRole("combobox", { name: "Tuning" }));
  await userEvent.click(await screen.findByRole("option", { name: "off" }));
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("combobox", { name: "Tuning" })).toHaveAccessibleDescription(
    "unsupported tuning",
  );
  expect(screen.getByRole("combobox", { name: "Master dial" })).toHaveAccessibleDescription(
    "unsupported dial",
  );
});

it("sends nothing and shows the field error for a stored tick rate that is not a number", async () => {
  const fetchMock = stubSnapshot({
    settings: { ...stationSettings, tick_rate_hz: "fast" } as unknown as Settings,
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <ServerForm />
    </StationProvider>,
  );
  await userEvent.click(await screen.findByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(screen.getByLabelText("Tick rate (Hz)")).toHaveAccessibleDescription("must be a number"),
  );
  expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([]);
});
