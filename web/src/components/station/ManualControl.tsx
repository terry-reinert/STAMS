import { useId, useState } from "react";

import { get, post } from "@/api/client";
import { MODES } from "@/api/types";
import type { AzEl, DeviceOut, Mode, Vfo } from "@/api/types";
import { Choice } from "@/components/station/Choice";
import { isRotator } from "@/components/station/deviceDraft";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { formatDeg, parseMhz } from "@/lib/format";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

const MANUAL_VFOS: readonly Vfo[] = ["main", "sub", "current"];

function devicePath(name: string, action: string): string {
  return `/devices/${encodeURIComponent(name)}/${action}`;
}

/** The chosen device while it still exists, else the first one listed. */
function useDeviceChoice(names: string[]): [string | null, (name: string) => void] {
  const [chosen, setChosen] = useState<string | null>(null);
  const current = chosen !== null && names.includes(chosen) ? chosen : (names[0] ?? null);
  return [current, setChosen];
}

interface Runner {
  blocked: boolean;
  run: (action: (device: string) => Promise<unknown>) => void;
}

/** Run one request at a time against `name`, toasting failures; blocked while busy or unset. */
function useRunner(name: string | null): Runner {
  const [busy, setBusy] = useState(false);
  const run = (action: (device: string) => Promise<unknown>) => {
    if (name === null) {
      return;
    }
    setBusy(true);
    action(name)
      .catch(reportError)
      .finally(() => setBusy(false));
  };
  return { blocked: busy || name === null, run };
}

function parseDeg(text: string): number | null {
  const trimmed = text.trim();
  return /^[+-]?(\d+\.?\d*|\.\d+)$/.test(trimmed) ? Number(trimmed) : null;
}

function targetOf(az: string, el: string): AzEl | null {
  const azimuth = parseDeg(az);
  const elevation = parseDeg(el);
  return azimuth === null || elevation === null
    ? null
    : { azimuth_deg: azimuth, elevation_deg: elevation };
}

interface NumberFieldProps {
  label: string;
  value: string;
  onChange: (value: string) => void;
}

function NumberField({ label, value, onChange }: NumberFieldProps) {
  const id = useId();
  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        className="num w-24"
        inputMode="decimal"
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
    </div>
  );
}

function RotatorControls({ names }: { names: string[] }) {
  const [name, setName] = useDeviceChoice(names);
  const [az, setAz] = useState("");
  const [el, setEl] = useState("");
  const [position, setPosition] = useState<{ name: string; at: AzEl } | null>(null);
  const { blocked, run } = useRunner(name);
  const target = targetOf(az, el);
  const read = async (rotator: string) => {
    setPosition({ name: rotator, at: await get<AzEl>(devicePath(rotator, "position")) });
  };
  const shown = position?.name === name ? position.at : null;

  return (
    <div className="flex flex-col gap-2">
      <Choice
        label="Rotator"
        value={name}
        options={names}
        onChange={setName}
        placeholder="No rotator"
      />
      <div className="flex items-end gap-2">
        <NumberField label="az" value={az} onChange={setAz} />
        <NumberField label="el" value={el} onChange={setEl} />
        <Button
          disabled={blocked || target === null}
          onClick={() => run((rotator) => post(devicePath(rotator, "rotor"), target))}
        >
          Go
        </Button>
        <Button
          variant="outline"
          disabled={blocked}
          onClick={() => run((rotator) => post(devicePath(rotator, "park")))}
        >
          Park
        </Button>
        <Button variant="outline" disabled={blocked} onClick={() => run(read)}>
          Read
        </Button>
      </div>
      {shown !== null && (
        <p className="num text-sm">
          az {formatDeg(shown.azimuth_deg)} el {formatDeg(shown.elevation_deg)}
        </p>
      )}
    </div>
  );
}

function RadioControls({ names }: { names: string[] }) {
  const [name, setName] = useDeviceChoice(names);
  const [vfo, setVfo] = useState<Vfo>("main");
  const [mhz, setMhz] = useState("");
  const [mode, setMode] = useState<Mode | null>(null);
  const { blocked, run } = useRunner(name);
  const hz = parseMhz(mhz);
  const mhzId = useId();

  return (
    <div className="flex flex-col gap-2">
      <Choice
        label="Radio"
        value={name}
        options={names}
        onChange={setName}
        placeholder="No radio"
      />
      <Choice
        label="VFO"
        value={vfo}
        options={MANUAL_VFOS}
        onChange={(next) => setVfo(next as Vfo)}
      />
      <div className="flex items-end gap-2">
        <div className="flex flex-col gap-1">
          <Label htmlFor={mhzId}>MHz</Label>
          <Input
            id={mhzId}
            className="num w-32"
            inputMode="decimal"
            value={mhz}
            onChange={(event) => setMhz(event.target.value)}
          />
        </div>
        <Button
          disabled={blocked || hz === null}
          onClick={() => run((radio) => post(devicePath(radio, "frequency"), { vfo, hz }))}
        >
          Set
        </Button>
        {hz === null && <span className="text-xs text-muted">enter MHz</span>}
      </div>
      <div className="flex items-end gap-2">
        <Choice
          label="Mode"
          value={mode}
          options={MODES}
          onChange={(next) => setMode(next as Mode)}
          placeholder="Mode"
        />
        <Button
          disabled={blocked || mode === null}
          onClick={() => run((radio) => post(devicePath(radio, "mode"), { vfo, mode }))}
        >
          Set mode
        </Button>
      </div>
    </div>
  );
}

function namesOf(devices: DeviceOut[]): string[] {
  return devices.map((device) => device.config.name);
}

/** Point a rotator, park it, or read it back; tune a radio's VFO and set its mode. */
export function ManualControl() {
  const { state } = useStation();
  const devices = Object.values(state.devices);
  return (
    <section className="flex flex-col gap-4 border border-border bg-panel p-3">
      <h2 className="label">Manual control</h2>
      <RotatorControls names={namesOf(devices.filter(isRotator))} />
      <RadioControls names={namesOf(devices.filter((device) => !isRotator(device)))} />
    </section>
  );
}
