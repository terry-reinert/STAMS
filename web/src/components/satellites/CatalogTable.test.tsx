import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { CatalogTable } from "@/components/satellites/CatalogTable";
import { useCatalog } from "@/hooks/useCatalog";
import { StationProvider } from "@/store";
import {
  bodiesPatched,
  callsTo,
  fakeConnector,
  satellite,
  stubSnapshot,
  transponder,
} from "@/test/fixtures";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function Harness({ onEdit }: { onEdit: (norad: number) => void }) {
  const catalog = useCatalog();
  return (
    <CatalogTable
      satellites={catalog.satellites}
      query={catalog.query}
      enabledOnly={catalog.enabledOnly}
      onQueryChange={catalog.setQuery}
      onEnabledOnlyChange={catalog.setEnabledOnly}
      onEdit={(sat) => onEdit(sat.norad_id)}
      onChanged={catalog.reload}
    />
  );
}

const iss = { ...satellite(25544, "ISS"), transponders: [transponder("u1", "FM voice")] };

const otherBox = () => screen.getByRole("checkbox", { name: "Enable AO-91" });

function mount(onEdit: (norad: number) => void = () => {}) {
  const fetchMock = stubSnapshot({ routes: { "/satellites": [iss, satellite(43017, "AO-91")] } });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <Harness onEdit={onEdit} />
    </StationProvider>,
  );
  return fetchMock;
}

it("lists each satellite with its NORAD id, transponders, and element age", async () => {
  mount();
  expect(await screen.findByText("ISS")).toBeInTheDocument();
  expect(screen.getByText("25544")).toBeInTheDocument();
  expect(screen.getByText("FM voice")).toBeInTheDocument();
  expect(screen.getByText("none")).toBeInTheDocument();
});

it("patches enabled when a checkbox is ticked, then reloads", async () => {
  const fetchMock = mount();
  await screen.findByText("ISS");
  const before = callsTo(fetchMock, "/api/v1/satellites?query=&enabled_only=false");
  await userEvent.click(screen.getByRole("checkbox", { name: "Enable ISS" }));
  await waitFor(() =>
    expect(bodiesPatched(fetchMock, "/api/v1/satellites/25544")).toEqual([{ enabled: true }]),
  );
  await waitFor(() =>
    expect(callsTo(fetchMock, "/api/v1/satellites?query=&enabled_only=false")).toBe(before + 1),
  );
});

it("locks the checkboxes while a patch is pending", async () => {
  const fetchMock = mount();
  await screen.findByText("ISS");
  const original = fetchMock.getMockImplementation() as (...args: unknown[]) => Promise<Response>;
  const release = { current: () => {} };
  fetchMock.mockImplementation((path: string, init?: RequestInit) =>
    init?.method === "PATCH"
      ? new Promise<Response>((resolve) => {
          release.current = () => resolve(new Response(null, { status: 204 }));
        })
      : original(path, init),
  );
  await userEvent.click(screen.getByRole("checkbox", { name: "Enable ISS" }));
  expect(otherBox()).toHaveAttribute("aria-disabled", "true");
  await act(async () => release.current());
  await waitFor(() => expect(otherBox()).not.toHaveAttribute("aria-disabled"));
});

it("hands the satellite to onEdit", async () => {
  const onEdit = vi.fn();
  mount(onEdit);
  await screen.findByText("ISS");
  await userEvent.click(screen.getAllByRole("button", { name: "Edit" })[0] as HTMLElement);
  expect(onEdit).toHaveBeenCalledWith(25544);
});

it("refetches with the query once typing pauses for 250 ms", async () => {
  const fetchMock = mount();
  await screen.findByText("ISS");
  vi.useFakeTimers({ shouldAdvanceTime: true });
  await userEvent.type(screen.getByRole("searchbox", { name: "Search satellites" }), "iss", {
    advanceTimers: vi.advanceTimersByTime,
  });
  expect(callsTo(fetchMock, "/api/v1/satellites?query=iss&enabled_only=false")).toBe(0);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(250);
  });
  await waitFor(() =>
    expect(callsTo(fetchMock, "/api/v1/satellites?query=iss&enabled_only=false")).toBe(1),
  );
});

it("refetches at once when the enabled-only switch changes", async () => {
  const fetchMock = mount();
  await screen.findByText("ISS");
  await userEvent.click(screen.getByRole("switch", { name: "Enabled only" }));
  await waitFor(() =>
    expect(callsTo(fetchMock, "/api/v1/satellites?query=&enabled_only=true")).toBe(1),
  );
});
