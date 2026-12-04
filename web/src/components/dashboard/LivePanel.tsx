import { useEffect, useState } from "react";

import { del, patch, post } from "@/api/client";
import { ACTIVE_STATES } from "@/api/types";
import type { AzEl, Look, SatelliteOut, TrackState, TrackStatus, Transponder } from "@/api/types";
import { CalNudge } from "@/components/dashboard/CalNudge";
import { SkyPlot } from "@/components/dashboard/SkyPlot";
import { Button } from "@/components/ui/button";
import { formatCountdown, formatDeg, formatHzOffset, formatMhz } from "@/lib/format";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

interface LivePanelProps {
  track: TrackStatus;
  satellite: SatelliteOut | undefined;
  path: Look[];
  onDismiss: () => void;
}

const STATE_LABELS: Record<TrackState, string> = {
  idle: "IDLE",
  armed: "ARMED",
  prepositioning: "PRE-POSITIONING",
  tracking: "TRACKING",
  parking: "PARKING",
  done: "DONE",
  aborted: "ABORTED",
};

function pillClass(state: TrackState): string {
  if (state === "aborted") {
    return "border-fault text-fault";
  }
  if (state === "done") {
    return "border-border text-muted";
  }
  return "border-accent-edge bg-accent-wash text-accent";
}

function formatAzEl(value: AzEl): string {
  return `${formatDeg(value.azimuth_deg)} / ${formatDeg(value.elevation_deg)}`;
}

function run(action: Promise<unknown>): void {
  action.catch(reportError);
}

function elevationFraction(track: TrackStatus): number {
  if (track.look === null || !track.max_elevation_deg) {
    return 0;
  }
  return Math.min(1, Math.max(0, track.look.elevation_deg / track.max_elevation_deg));
}

function Readout({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="label">{label}</div>
      <div className="num text-2xl">{value}</div>
    </div>
  );
}

function Pointing({ track }: { track: TrackStatus }) {
  const at = track.look ?? track.commanded;
  const range = track.look === null ? "—" : `${Math.round(track.look.range_km)} km`;
  return (
    <div className="flex flex-col gap-1">
      <div className="flex gap-6">
        <Readout label="AZ" value={at === null ? "—" : formatDeg(at.azimuth_deg)} />
        <Readout label="EL" value={at === null ? "—" : formatDeg(at.elevation_deg)} />
        <Readout label="RANGE" value={range} />
      </div>
      {track.commanded !== null && track.readback !== null && (
        <p className="num text-xs text-muted">
          cmd {formatAzEl(track.commanded)} · read {formatAzEl(track.readback)}
        </p>
      )}
      <div className="h-1.5 w-full bg-control">
        <div className="h-full bg-accent" style={{ width: `${elevationFraction(track) * 100}%` }} />
      </div>
    </div>
  );
}

interface FrequencyRowProps {
  label: string;
  sat: number | null;
  radio: number | null;
  mode: string | null;
  device: string | null;
}

function FrequencyRow({ label, sat, radio, mode, device }: FrequencyRowProps) {
  return (
    <div className="flex items-baseline gap-2">
      <span className="label w-6">{label}</span>
      <span className="num text-lg">{sat === null ? "—" : formatMhz(sat)}</span>
      {mode !== null && <span className="label">{mode.toUpperCase()}</span>}
      {sat !== null && radio !== null && (
        <span className="num text-sm text-muted">{formatHzOffset(radio - sat)}</span>
      )}
      {device !== null && <span className="text-xs text-muted">→ {device}</span>}
    </div>
  );
}

function Frequencies({
  track,
  transponder,
}: {
  track: TrackStatus;
  transponder: Transponder | undefined;
}) {
  const retunes = `${track.retune_count} ${track.retune_count === 1 ? "retune" : "retunes"}`;
  return (
    <div className="flex flex-col gap-1">
      <FrequencyRow
        label="DN"
        sat={track.f_down_sat}
        radio={track.f_down_radio}
        mode={transponder?.downlink_mode ?? null}
        device={track.downlink}
      />
      <FrequencyRow
        label="UP"
        sat={track.f_up_sat}
        radio={track.f_up_radio}
        mode={transponder?.uplink_mode ?? null}
        device={track.uplink}
      />
      {track.followers.length > 0 && (
        <p className="text-xs text-muted">followers: {track.followers.join(", ")}</p>
      )}
      <p className="text-xs text-muted">
        tuning {track.tuning} · {retunes}
      </p>
    </div>
  );
}

function Actions({ track, onDismiss }: { track: TrackStatus; onDismiss: () => void }) {
  if (ACTIVE_STATES.has(track.state)) {
    return <Button onClick={() => run(del("/track"))}>Stop</Button>;
  }
  const rotator = track.rotator;
  return (
    <>
      {rotator !== null && (
        <Button onClick={() => run(post(`/devices/${encodeURIComponent(rotator)}/park`))}>
          Park
        </Button>
      )}
      <Button variant="outline" onClick={onDismiss}>
        Dismiss
      </Button>
    </>
  );
}

function Header({
  track,
  transponder,
}: {
  track: TrackStatus;
  transponder: Transponder | undefined;
}) {
  const title =
    transponder === undefined ? track.name : `${track.name} · ${transponder.description}`;
  return (
    <div className="flex items-center justify-between">
      <h2 className="text-base font-medium">{title}</h2>
      <span className="flex items-center gap-2">
        {track.origin === "scheduler" && (
          <span className="label rounded-full border border-border px-2 py-0.5 text-muted">
            AUTO
          </span>
        )}
        <span className={`label rounded-full border px-2 py-0.5 ${pillClass(track.state)}`}>
          {STATE_LABELS[track.state]}
        </span>
      </span>
    </div>
  );
}

function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

function SkyColumn({ track, path }: { track: TrackStatus; path: Look[] }) {
  const now = useNow();
  const at = track.look ?? track.commanded;
  const marker = at === null ? null : { az: at.azimuth_deg, el: at.elevation_deg };
  const seconds = track.los === null ? null : (Date.parse(track.los) - now) / 1000;
  return (
    <div className="flex flex-col items-center gap-1">
      <SkyPlot path={path} marker={marker} size={220} />
      {seconds !== null && <p className="label">LOS {formatCountdown(seconds)}</p>}
    </div>
  );
}

function Calibration({ track }: { track: TrackStatus }) {
  const { setTrack } = useStation();
  const [calibrating, setCalibrating] = useState(false);
  if (!ACTIVE_STATES.has(track.state) || track.tuning === "off") {
    return null;
  }
  const calibrate = (down: number, up: number) => {
    setCalibrating(true);
    patch<TrackStatus>("/track/calibration", { cal_down_hz: down, cal_up_hz: up })
      .then(setTrack)
      .catch(reportError)
      .finally(() => setCalibrating(false));
  };
  return (
    <CalNudge
      down={track.cal_down_hz}
      up={track.cal_up_hz}
      disabled={calibrating}
      onChange={calibrate}
    />
  );
}

export function LivePanel({ track, satellite, path, onDismiss }: LivePanelProps) {
  const transponder = satellite?.transponders.find((t) => t.uuid === track.transponder_uuid);
  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-4">
      <Header track={track} transponder={transponder} />
      <div className="flex gap-4">
        <SkyColumn track={track} path={path} />
        <div className="flex min-w-0 flex-1 flex-col gap-3">
          <Pointing track={track} />
          <Frequencies track={track} transponder={transponder} />
        </div>
      </div>
      {track.reason !== null && <p className="text-sm text-muted">{track.reason}</p>}
      <Calibration track={track} />
      <div className="flex gap-2">
        <Actions track={track} onDismiss={onDismiss} />
      </div>
    </section>
  );
}
