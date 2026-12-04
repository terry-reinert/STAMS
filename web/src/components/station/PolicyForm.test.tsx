import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import type { PttPolicy, Settings } from "@/api/types";
import { PolicyForm } from "@/components/station/PolicyForm";
import { StationProvider } from "@/store";
import { bodiesPatched, fakeConnector, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function mount(policy: PttPolicy) {
  const fetchMock = stubSnapshot({
    settings: { location: null, ptt_policy: policy } as unknown as Settings,
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <PolicyForm />
    </StationProvider>,
  );
  return fetchMock;
}

async function choose(option: string) {
  await userEvent.click(await screen.findByRole("combobox", { name: "PTT policy" }));
  await userEvent.click(await screen.findByRole("option", { name: option }));
}

it("asks before allowing keying and patches only after Confirm", async () => {
  const fetchMock = mount("never");
  await choose("manual");
  expect(
    await screen.findByText("Allow keying the transmitter from the UI and command line?"),
  ).toBeInTheDocument();
  expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([]);
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([{ ptt_policy: "manual" }]),
  );
});

it("patches nothing when the confirmation is cancelled", async () => {
  const fetchMock = mount("never");
  await choose("auto");
  await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull());
  expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([]);
});

it("patches never without a dialog", async () => {
  const fetchMock = mount("auto");
  await choose("never");
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/settings")).toEqual([{ ptt_policy: "never" }]),
  );
  expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
});
