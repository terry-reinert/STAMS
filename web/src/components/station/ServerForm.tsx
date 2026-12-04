import { useState } from "react";

import type { MasterDial, Settings, TuningMode } from "@/api/types";
import { Choice } from "@/components/station/Choice";
import { FieldError, TextField } from "@/components/station/TextField";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { useSettingsPatch } from "@/hooks/useSettingsPatch";
import { reportUnplaced } from "@/lib/toast";
import { useStation } from "@/store";

const TUNING_MODES: readonly TuningMode[] = ["full", "downlink_only", "uplink_only", "off"];
const MASTER_DIALS: readonly MasterDial[] = ["downlink", "uplink", "both"];
const BIND_NOTE = "A non-loopback bind needs a restart and has no authentication.";

interface Draft {
  bind: string;
  tickRate: string;
  tuning: TuningMode;
  masterDial: MasterDial;
  horizon: string;
}

/** The settings path each draft field edits; an error on any of these shows next to its field. */
const FIELD_PATHS = {
  bind: "server.bind",
  tickRate: "tick_rate_hz",
  tuning: "doppler.tuning",
  masterDial: "doppler.master_dial",
  horizon: "scheduler.horizon_hours",
} as const satisfies Record<keyof Draft, string>;

const RENDERED_PATHS: ReadonlySet<string> = new Set(Object.values(FIELD_PATHS));

function renderedKey(field: string): string | undefined {
  return RENDERED_PATHS.has(field) ? field : undefined;
}

function draftOf(settings: Settings): Draft {
  return {
    bind: settings.server.bind,
    tickRate: String(settings.tick_rate_hz),
    tuning: settings.doppler.tuning,
    masterDial: settings.doppler.master_dial,
    horizon: String(settings.scheduler.horizon_hours),
  };
}

/** The settings keys whose draft value differs from what is stored, nested as the API expects. */
function changesOf(settings: Settings, draft: Draft): Record<string, unknown> {
  const changes: Record<string, unknown> = {};
  const doppler: Record<string, unknown> = {};
  if (draft.bind !== settings.server.bind) {
    changes["server"] = { bind: draft.bind };
  }
  if (Number(draft.tickRate) !== settings.tick_rate_hz) {
    changes["tick_rate_hz"] = Number(draft.tickRate);
  }
  if (draft.tuning !== settings.doppler.tuning) {
    doppler["tuning"] = draft.tuning;
  }
  if (draft.masterDial !== settings.doppler.master_dial) {
    doppler["master_dial"] = draft.masterDial;
  }
  if (Object.keys(doppler).length > 0) {
    changes["doppler"] = doppler;
  }
  if (Number(draft.horizon) !== settings.scheduler.horizon_hours) {
    changes["scheduler"] = { horizon_hours: Number(draft.horizon) };
  }
  return changes;
}

function blank(draft: Draft): boolean {
  return [draft.bind, draft.tickRate, draft.horizon].some((text) => text.trim() === "");
}

/** An error for each numeric field whose text is not a finite number. */
function numberErrors(draft: Draft): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!Number.isFinite(Number(draft.tickRate))) {
    errors["tick_rate_hz"] = "must be a number";
  }
  if (!Number.isFinite(Number(draft.horizon))) {
    errors["scheduler.horizon_hours"] = "must be a number";
  }
  return errors;
}

function ServerFields({ settings }: { settings: Settings }) {
  const patchSettings = useSettingsPatch();
  const [draft, setDraft] = useState(() => draftOf(settings));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const changes = changesOf(settings, draft);
  const set = (change: Partial<Draft>) => setDraft({ ...draft, ...change });

  const save = async () => {
    const invalid = numberErrors(draft);
    setErrors(invalid);
    if (Object.keys(invalid).length > 0) {
      return;
    }
    setBusy(true);
    try {
      await patchSettings(changes);
    } catch (err) {
      setErrors(reportUnplaced(err, renderedKey));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <TextField
        id="server-bind"
        label="Bind address"
        value={draft.bind}
        note={BIND_NOTE}
        error={errors[FIELD_PATHS.bind]}
        onChange={(bind) => set({ bind })}
      />
      <TextField
        id="server-tick-rate"
        numeric
        label="Tick rate (Hz)"
        value={draft.tickRate}
        error={errors[FIELD_PATHS.tickRate]}
        onChange={(tickRate) => set({ tickRate })}
      />
      <div className="flex flex-col gap-1">
        <Label htmlFor="server-tuning">Tuning</Label>
        <Choice
          id="server-tuning"
          label="Tuning"
          value={draft.tuning}
          options={TUNING_MODES}
          describedBy={errors[FIELD_PATHS.tuning] === undefined ? undefined : "server-tuning-error"}
          onChange={(tuning) => set({ tuning: tuning as TuningMode })}
        />
        <FieldError id="server-tuning-error" message={errors[FIELD_PATHS.tuning]} />
      </div>
      <div className="flex flex-col gap-1">
        <Label htmlFor="server-master-dial">Master dial</Label>
        <Choice
          id="server-master-dial"
          label="Master dial"
          value={draft.masterDial}
          options={MASTER_DIALS}
          describedBy={
            errors[FIELD_PATHS.masterDial] === undefined ? undefined : "server-master-dial-error"
          }
          onChange={(masterDial) => set({ masterDial: masterDial as MasterDial })}
        />
        <FieldError id="server-master-dial-error" message={errors[FIELD_PATHS.masterDial]} />
      </div>
      <TextField
        id="server-horizon"
        numeric
        label="Scheduler horizon (hours)"
        value={draft.horizon}
        error={errors[FIELD_PATHS.horizon]}
        onChange={(horizon) => set({ horizon })}
      />
      <Button
        className="self-start"
        disabled={busy || blank(draft) || Object.keys(changes).length === 0}
        onClick={save}
      >
        Save
      </Button>
    </>
  );
}

/** Server bind, tick rate, Doppler tuning, and scheduler horizon, saved in one patch. */
export function ServerForm() {
  const { settings } = useStation();
  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <h2 className="label">Server and Doppler</h2>
      {settings !== null && (
        <ServerFields key={JSON.stringify(draftOf(settings))} settings={settings} />
      )}
    </section>
  );
}
