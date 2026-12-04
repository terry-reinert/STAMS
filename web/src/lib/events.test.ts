import { describe, expect, it } from "vitest";

import type { DeviceOut, StationEvent, TrackStatus } from "@/api/types";
import { EMPTY_STATE, FRAME_LIMIT, LOG_LIMIT, applyEvent, describeEvent } from "@/lib/events";
import type { StationState } from "@/lib/events";
import { decoder, frame, scheduledPass } from "@/test/fixtures";

const TIME = "2026-12-03T17:40:10Z";

function event(type: string, data: unknown = undefined): StationEvent {
  return { type, time: TIME, data };
}

function trackStatus(overrides: Partial<TrackStatus> = {}): TrackStatus {
  return {
    state: "tracking",
    norad_id: 25544,
    name: "ISS",
    aos: null,
    los: null,
    max_elevation_deg: null,
    rotator: "g5500",
    path_mode: "normal",
    crosses_stop: false,
    commanded: null,
    readback: null,
    look: null,
    command_count: 0,
    reason: null,
    pass_id: 1,
    transponder_uuid: null,
    uplink: null,
    downlink: null,
    followers: [],
    f_down_sat: null,
    f_up_sat: null,
    f_down_radio: null,
    f_up_radio: null,
    retune_count: 0,
    tuning: "full",
    cal_down_hz: null,
    cal_up_hz: null,
    origin: "manual",
    ...overrides,
  };
}

function reasonOf(ev: StationEvent | undefined): string | undefined {
  return (ev?.data as { reason?: string } | undefined)?.reason;
}

const HEALTH = { state: "faulted", message: "timeout", since: TIME, last_value: null };

function withDevice(): StationState {
  const device = {
    config: { name: "ic9100" },
    health: { state: "connected", message: "", since: TIME, last_value: null },
  } as unknown as DeviceOut;
  return { ...EMPTY_STATE, devices: { ic9100: device } };
}

describe("applyEvent", () => {
  it("replaces the track on track.tick without logging", () => {
    const status = trackStatus();
    const next = applyEvent(EMPTY_STATE, event("track.tick", status));
    expect(next.track).toBe(status);
    expect(next.log).toEqual([]);
  });

  it("replaces the track on track.state and logs it", () => {
    const status = trackStatus({ state: "done" });
    const ev = event("track.state", status);
    const next = applyEvent(EMPTY_STATE, ev);
    expect(next.track).toBe(status);
    expect(next.log).toEqual([ev]);
  });

  it("replaces a known device's health", () => {
    const state = withDevice();
    const next = applyEvent(state, event("device.health", { name: "ic9100", ...HEALTH }));
    expect(next.devices["ic9100"]?.health).toEqual(HEALTH);
    expect(next.devices["ic9100"]?.config.name).toBe("ic9100");
    expect(state.devices["ic9100"]?.health.state).toBe("connected");
  });

  it("ignores health for an unknown device but still logs it", () => {
    const next = applyEvent(EMPTY_STATE, event("device.health", { name: "nope", ...HEALTH }));
    expect(next.devices).toEqual({});
    expect(next.log).toHaveLength(1);
  });

  it("replaces a source's status", () => {
    const status = {
      name: "celestrak",
      last_ok: TIME,
      last_attempt: TIME,
      last_error: null,
      halted: false,
      message: "ok",
    };
    const next = applyEvent(EMPTY_STATE, event("source.status", status));
    expect(next.sources["celestrak"]).toBe(status);
  });

  it("counts catalog updates and settings changes", () => {
    const afterCatalog = applyEvent(
      EMPTY_STATE,
      event("catalog.updated", { source: "a", records: 1 }),
    );
    expect(afterCatalog.catalogVersion).toBe(1);
    expect(afterCatalog.settingsVersion).toBe(0);
    const afterSettings = applyEvent(
      afterCatalog,
      event("settings.changed", { changed: ["doppler"] }),
    );
    expect(afterSettings.settingsVersion).toBe(1);
    expect(afterSettings.catalogVersion).toBe(1);
  });

  it("counts schedule updates", () => {
    const next = applyEvent(
      EMPTY_STATE,
      event("schedule.updated", { reason: "auto", next: null, count: 0 }),
    );
    expect(next.scheduleVersion).toBe(1);
    expect(next.catalogVersion).toBe(0);
  });

  it("does not log pong", () => {
    expect(applyEvent(EMPTY_STATE, event("pong")).log).toEqual([]);
  });

  it("logs oldest first and trims to the limit", () => {
    let state = EMPTY_STATE;
    for (let i = 0; i < LOG_LIMIT + 5; i += 1) {
      state = applyEvent(state, event("track.alert", { reason: `r${i}` }));
    }
    expect(state.log).toHaveLength(LOG_LIMIT);
    expect(reasonOf(state.log[0])).toBe("r5");
    expect(reasonOf(state.log.at(-1))).toBe(`r${LOG_LIMIT + 4}`);
  });

  it("keeps the connected flag and does not mutate its input", () => {
    const state = { ...EMPTY_STATE, connected: true };
    const next = applyEvent(state, event("catalog.updated", { source: "a", records: 1 }));
    expect(next.connected).toBe(true);
    expect(state.catalogVersion).toBe(0);
    expect(state.log).toEqual([]);
  });
});

describe("describeEvent", () => {
  it.each([
    [event("track.alert", { reason: "stalled", norad_id: 1, rotator: "g5500" }), "stalled g5500"],
    [
      event("track.alert", { reason: "radio failed", device: "ic9100", norad_id: 1 }),
      "radio failed ic9100",
    ],
    [event("device.health", { name: "ic9100", ...HEALTH }), "ic9100: faulted timeout"],
    [event("device.health", { name: "ic9100", ...HEALTH, message: "" }), "ic9100: faulted"],
    [
      event("source.status", {
        name: "celestrak",
        last_ok: null,
        last_attempt: null,
        last_error: null,
        halted: false,
        message: "downloaded",
      }),
      "celestrak: downloaded",
    ],
    [event("catalog.updated", { source: "amsat", records: 42 }), "amsat: 42 records"],
    [event("settings.changed", { changed: ["doppler", "devices"] }), "settings: doppler, devices"],
    [
      event("track.state", trackStatus({ state: "aborted", reason: "stalled" })),
      "ISS aborted stalled",
    ],
    [event("track.state", trackStatus({ state: "tracking" })), "ISS tracking"],
    [
      event("schedule.updated", { reason: "forced", next: null, count: 2 }),
      "Schedule updated (forced)",
    ],
    [
      event("schedule.updated", {
        reason: "settings",
        next: scheduledPass({ name: "AO-91", aos: "2026-12-03T13:05:09Z" }),
        count: 1,
      }),
      "Schedule updated (settings), next AO-91 at 13:05",
    ],
    [event("pong"), "pong"],
  ])("describes %j as %s", (ev, expected) => {
    expect(describeEvent(ev)).toBe(expected);
  });
});

describe("telemetry events", () => {
  it("keeps frames newest last, capped at the frame limit", () => {
    let state = EMPTY_STATE;
    for (let id = 1; id <= FRAME_LIMIT + 5; id += 1) {
      state = applyEvent(state, event("telemetry.frame", frame(id)));
    }
    expect(state.frames).toHaveLength(FRAME_LIMIT);
    expect(state.frames[0]?.id).toBe(6);
    expect(state.frames.at(-1)?.id).toBe(FRAME_LIMIT + 5);
  });

  it("ignores a frame it already holds", () => {
    const once = applyEvent(EMPTY_STATE, event("telemetry.frame", frame(1)));
    expect(applyEvent(once, event("telemetry.frame", frame(1))).frames).toHaveLength(1);
  });

  it("does not log a frame", () => {
    expect(applyEvent(EMPTY_STATE, event("telemetry.frame", frame(1))).log).toEqual([]);
  });

  it("updates a decoder's health and logs it", () => {
    const state: StationState = {
      ...EMPTY_STATE,
      decoders: { dec: decoder("dec", "connected") },
    };
    const next = applyEvent(
      state,
      event("decoder.health", {
        name: "dec",
        state: "faulted",
        message: "no input",
        since: TIME,
        last_value: null,
      }),
    );
    expect(next.decoders["dec"]?.health.state).toBe("faulted");
    expect(next.decoders["dec"]?.config.name).toBe("dec");
    expect(describeEvent(next.log[0] as StationEvent)).toBe("dec: faulted no input");
  });

  it("ignores health for an unknown decoder", () => {
    const next = applyEvent(EMPTY_STATE, event("decoder.health", { name: "x", state: "faulted" }));
    expect(next.decoders).toEqual({});
  });
});
