import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, expect, it, vi } from "vitest";

import type { Settings, SourceConfig } from "@/api/types";
import { SourceDialog } from "@/components/station/SourceDialog";
import { StationProvider } from "@/store";
import { fakeConnector, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const configured: SourceConfig = { name: "je9pel", enabled: true, settings: {} };

it("disables Save while a JSON field holds text that does not parse", async () => {
  stubSnapshot({
    settings: { location: null, sources: [configured] } as unknown as Settings,
    routes: {
      "/schema/drivers": { radios: {}, rotators: {} },
      "/schema/sources": {
        element_sources: {},
        transponder_sources: { je9pel: { properties: { extra: { type: "array" } } } },
      },
    },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <SourceDialog source={configured} onClose={() => {}} />
    </StationProvider>,
  );
  const extra = await screen.findByLabelText("Extra");
  await userEvent.type(extra, "{{");
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  await userEvent.clear(extra);
  expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
});

it("places a settings error under its field and keeps the dialog open", async () => {
  const detail = [{ field: "sources[0].settings.extra", message: "must be a list" }];
  stubSnapshot({
    settings: { location: null, sources: [configured] } as unknown as Settings,
    routes: {
      "/schema/drivers": { radios: {}, rotators: {} },
      "/schema/sources": {
        element_sources: {},
        transponder_sources: { je9pel: { properties: { extra: { type: "string" } } } },
      },
    },
    posts: { "/settings": { status: 422, body: { detail } } },
  });
  const onClose = vi.fn();
  render(
    <StationProvider connect={fakeConnector().connect}>
      <SourceDialog source={configured} onClose={onClose} />
    </StationProvider>,
  );
  await userEvent.type(await screen.findByLabelText("Extra"), "x");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("must be a list")).toBeInTheDocument();
  expect(onClose).not.toHaveBeenCalled();
});

function mountWithErrors(detail: { field: string; message: string }[], onClose = vi.fn()) {
  stubSnapshot({
    settings: { location: null, sources: [configured] } as unknown as Settings,
    routes: {
      "/schema/drivers": { radios: {}, rotators: {} },
      "/schema/sources": {
        element_sources: {},
        transponder_sources: { je9pel: { properties: { groups: { type: "string" } } } },
      },
    },
    posts: { "/settings": { status: 422, body: { detail } } },
  });
  render(
    <StationProvider connect={fakeConnector().connect}>
      <SourceDialog source={configured} onClose={onClose} />
    </StationProvider>,
  );
}

it("places an indexed error under its base field", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  mountWithErrors([
    { field: "sources[0].settings.groups[1]", message: "unknown group" },
    { field: "sources[0].settings.groups[2]", message: "duplicate group" },
  ]);
  await userEvent.type(await screen.findByLabelText("Groups"), "x");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("unknown group; duplicate group")).toBeInTheDocument();
  expect(error).not.toHaveBeenCalled();
});

it("toasts an error that matches no rendered field", async () => {
  const error = vi.spyOn(toast, "error").mockReturnValue("id");
  mountWithErrors([
    { field: "sources[0].settings.groups", message: "bad groups" },
    { field: "sources[0].settings.nonsense", message: "no such key" },
  ]);
  await userEvent.type(await screen.findByLabelText("Groups"), "x");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("bad groups")).toBeInTheDocument();
  await waitFor(() =>
    expect(error).toHaveBeenCalledWith("sources[0].settings.nonsense: no such key"),
  );
});
