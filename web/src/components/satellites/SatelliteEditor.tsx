import { useState } from "react";
import { toast } from "sonner";

import { ApiError, patch } from "@/api/client";
import type { Role, SatelliteOut, Transponder, TransponderOverride } from "@/api/types";
import { ROLES } from "@/api/types";
import {
  changesOf,
  configOf,
  DEFAULT_CHOICE,
  draftOf,
  NO_DEFAULT_TRANSPONDER,
  placeErrors,
  validate,
} from "@/components/satellites/editorDraft";
import type { EditorDraft, EditorErrors } from "@/components/satellites/editorDraft";
import { TransponderDialog } from "@/components/satellites/TransponderDialog";
import { TransponderList } from "@/components/satellites/TransponderList";
import { Choice } from "@/components/station/Choice";
import { FieldError, TextField } from "@/components/station/TextField";
import { Button } from "@/components/ui/button";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

const ROLE_LABELS: Record<Role, string> = {
  uplink: "Uplink",
  downlink: "Downlink",
  rotator: "Rotator",
};

const isRotator = (capabilities: object): boolean => "az_min_deg" in capabilities;

function useDeviceOptions(): Record<Role, string[]> {
  const { state } = useStation();
  const devices = Object.values(state.devices);
  const names = (rotators: boolean) =>
    devices
      .filter((entry) => isRotator(entry.capabilities) === rotators)
      .map((entry) => entry.config.name);
  return { uplink: names(false), downlink: names(false), rotator: names(true) };
}

interface DevicesProps {
  draft: EditorDraft;
  onChange: (devices: EditorDraft["devices"]) => void;
}

function DeviceOverrides({ draft, onChange }: DevicesProps) {
  const options = useDeviceOptions();
  const choose = (role: Role, name: string) => {
    const { [role]: _removed, ...rest } = draft.devices;
    onChange(name === DEFAULT_CHOICE ? rest : { ...rest, [role]: name });
  };
  return (
    <fieldset className="grid grid-cols-3 gap-3">
      <legend className="label">Device overrides</legend>
      {ROLES.map((role) => {
        const held = draft.devices[role];
        const known = options[role];
        const choices = held === undefined || known.includes(held) ? known : [...known, held];
        return (
          <Choice
            key={role}
            label={ROLE_LABELS[role]}
            value={held ?? DEFAULT_CHOICE}
            options={[DEFAULT_CHOICE, ...choices]}
            onChange={(name) => choose(role, name)}
          />
        );
      })}
    </fieldset>
  );
}

interface ScalarsProps {
  draft: EditorDraft;
  errors: EditorErrors;
  satellite: SatelliteOut;
  update: (change: Partial<EditorDraft>) => void;
}

function Scalars({ draft, errors, satellite, update }: ScalarsProps) {
  const labels = Object.fromEntries(
    satellite.transponders.map((entry) => [entry.uuid, entry.description]),
  );
  const field = (key: keyof EditorDraft, name: string, id: string, label: string) => (
    <TextField
      id={id}
      label={label}
      numeric
      value={draft[key] as string}
      error={errors[name]}
      onChange={(value) => update({ [key]: value })}
    />
  );
  return (
    <div className="grid grid-cols-3 gap-3">
      {field("priority", "priority", "sat-priority", "Priority")}
      {field("minElevation", "min_elevation_deg", "sat-min-el", "Minimum elevation (deg)")}
      <div className="flex flex-col gap-1">
        <span className="label">Default transponder</span>
        <Choice
          label="Default transponder"
          value={draft.defaultTransponder ?? NO_DEFAULT_TRANSPONDER}
          options={[NO_DEFAULT_TRANSPONDER, ...Object.keys(labels)]}
          labels={labels}
          onChange={(uuid) =>
            update({ defaultTransponder: uuid === NO_DEFAULT_TRANSPONDER ? null : uuid })
          }
        />
        <FieldError id="sat-default-error" message={errors["default_transponder"]} />
      </div>
      {field("calDown", "cal_down_hz", "sat-cal-down", "Downlink calibration (Hz)")}
      {field("calUp", "cal_up_hz", "sat-cal-up", "Uplink calibration (Hz)")}
    </div>
  );
}

/** Toast what has no input in the editor and return the messages that do. */
function reportUnplaced(err: unknown, draft: EditorDraft): EditorErrors {
  if (!(err instanceof ApiError) || err.fields.length === 0) {
    reportError(err);
    return {};
  }
  const { errors, unplaced } = placeErrors(err, draft);
  if (unplaced.length > 0) {
    reportError(unplaced.join("; "));
  }
  return errors;
}

function useSave(
  satellite: SatelliteOut,
  draft: EditorDraft,
  onSaved: (saved: SatelliteOut) => void,
) {
  const [errors, setErrors] = useState<EditorErrors>({});
  const [busy, setBusy] = useState(false);
  const save = async () => {
    const local = validate(draft);
    setErrors(local);
    if (Object.keys(local).length > 0) {
      return;
    }
    setBusy(true);
    try {
      const reply = await patch<SatelliteOut | undefined>(
        `/satellites/${satellite.norad_id}`,
        changesOf(satellite.config, draft),
      );
      toast.success("saved");
      onSaved(reply ?? { ...satellite, config: configOf(satellite.config, draft) });
    } catch (err) {
      setErrors(reportUnplaced(err, draft));
    } finally {
      setBusy(false);
    }
  };
  return { errors, busy, save };
}

interface EditorProps {
  satellite: SatelliteOut;
  onSaved: () => void;
}

/** Edit one satellite's tracking settings and transponder overrides, saved together. */
export function SatelliteEditor(props: EditorProps) {
  const { satellite } = props;
  return (
    <EditorBody key={`${satellite.norad_id}|${JSON.stringify(satellite.config)}`} {...props} />
  );
}

function EditorBody({ satellite, onSaved }: EditorProps) {
  const [draft, setDraft] = useState(() => draftOf(satellite.config));
  const [editing, setEditing] = useState<Transponder | null>(null);
  const [saved, setSaved] = useState(satellite);
  const { errors, busy, save } = useSave(saved, draft, (next) => {
    setSaved(next);
    onSaved();
  });
  const update = (change: Partial<EditorDraft>) =>
    setDraft((current) => ({ ...current, ...change }));
  const apply = (uuid: string, override: TransponderOverride | null) => {
    const others = draft.overrides.filter((entry) => entry.uuid !== uuid);
    const kept = draft.overrides.some((entry) => entry.uuid === uuid);
    const next =
      override === null
        ? others
        : kept
          ? draft.overrides.map((entry) => (entry.uuid === uuid ? override : entry))
          : [...others, override];
    update({ overrides: next });
  };
  return (
    <section className="flex flex-col gap-4 border border-border bg-panel p-3">
      <h2 className="label">
        {satellite.name} <span className="num text-muted">{satellite.norad_id}</span>
      </h2>
      <Scalars draft={draft} errors={errors} satellite={satellite} update={update} />
      <DeviceOverrides draft={draft} onChange={(devices) => update({ devices })} />
      <TransponderList
        transponders={saved.transponders}
        config={{ ...saved.config, transponders: draft.overrides }}
        errors={errors}
        onEdit={setEditing}
      />
      <div>
        <Button disabled={busy} onClick={save}>
          Save
        </Button>
      </div>
      {editing !== null && (
        <TransponderDialog
          transponder={editing}
          override={draft.overrides.find((entry) => entry.uuid === editing.uuid)}
          onApply={(override) => apply(editing.uuid, override)}
          onClose={() => setEditing(null)}
        />
      )}
    </section>
  );
}
