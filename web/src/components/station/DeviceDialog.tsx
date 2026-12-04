import { useState } from "react";

import { ApiError, patch, post } from "@/api/client";
import type { DeviceConfig, Role } from "@/api/types";
import {
  configOf,
  changesOf,
  draftOf,
  KIND_ROLES,
  NO_ERRORS,
  placeErrors,
} from "@/components/station/deviceDraft";
import type { DeviceKind, Draft, PlacedErrors } from "@/components/station/deviceDraft";
import { SchemaForm } from "@/components/station/SchemaForm";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useSchemas } from "@/hooks/useSchemas";
import type { DriverSchemas } from "@/hooks/useSchemas";
import { fieldsOf } from "@/lib/schema";
import type { JsonSchema, SchemaField } from "@/lib/schema";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

const GROUPS: { kind: DeviceKind; key: keyof DriverSchemas; label: string }[] = [
  { kind: "radio", key: "radios", label: "Radios" },
  { kind: "rotator", key: "rotators", label: "Rotators" },
];

function schemaFor(drivers: DriverSchemas | undefined, draft: Draft): JsonSchema | undefined {
  const group = GROUPS.find((candidate) => candidate.kind === draft.kind);
  return group === undefined ? undefined : drivers?.[group.key][draft.driver];
}

function FieldError({ id, message }: { id: string; message: string | undefined }) {
  return message === undefined ? null : (
    <p id={id} className="text-xs text-fault">
      {message}
    </p>
  );
}

interface TextFieldProps {
  id: string;
  label: string;
  value: string;
  error: string | undefined;
  onChange: (value: string) => void;
  numeric?: boolean;
}

function TextField({ id, label, value, error, onChange, numeric = false }: TextFieldProps) {
  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type={numeric ? "number" : "text"}
        step={numeric ? "any" : undefined}
        value={value}
        aria-describedby={error === undefined ? undefined : `${id}-error`}
        onChange={(event) => onChange(event.target.value)}
      />
      <FieldError id={`${id}-error`} message={error} />
    </div>
  );
}

interface DriverSelectProps {
  drivers: DriverSchemas | undefined;
  draft: Draft;
  error: string | undefined;
  onChange: (kind: DeviceKind, driver: string) => void;
}

function DriverSelect({ drivers, draft, error, onChange }: DriverSelectProps) {
  const groups = GROUPS.map((group) => ({
    ...group,
    names: Object.keys(drivers?.[group.key] ?? {}),
  }));
  const items = groups.flatMap(({ kind, names }) =>
    names.map((name) => ({ value: `${kind}:${name}`, label: name })),
  );
  const pick = (value: string | null) => {
    const [kind, driver] = (value ?? "").split(":");
    if (driver !== undefined) {
      onChange(kind as DeviceKind, driver);
    }
  };
  return (
    <div className="flex flex-col gap-1">
      <Label>Driver</Label>
      <Select
        value={draft.kind === null ? null : `${draft.kind}:${draft.driver}`}
        items={items}
        onValueChange={pick}
      >
        <SelectTrigger
          aria-label="Driver"
          aria-describedby={error === undefined ? undefined : "device-driver-error"}
          className="w-full"
        >
          <SelectValue placeholder="Choose a driver" />
        </SelectTrigger>
        <SelectContent>
          {groups.map(({ kind, label, names }) => (
            <SelectGroup key={kind}>
              <SelectLabel>{label}</SelectLabel>
              {names.map((name) => (
                <SelectItem key={name} value={`${kind}:${name}`}>
                  {name}
                </SelectItem>
              ))}
            </SelectGroup>
          ))}
        </SelectContent>
      </Select>
      <FieldError id="device-driver-error" message={error} />
    </div>
  );
}

interface RoleChecksProps {
  kind: DeviceKind;
  roles: Role[];
  error: string | undefined;
  onChange: (roles: Role[]) => void;
}

function RoleChecks({ kind, roles, error, onChange }: RoleChecksProps) {
  const toggle = (role: Role, checked: boolean) =>
    onChange(checked ? [...roles, role] : roles.filter((held) => held !== role));
  return (
    <fieldset className="flex flex-col gap-1">
      <legend className="label">Roles</legend>
      <div className="flex gap-4">
        {KIND_ROLES[kind].map((role) => (
          <span key={role} className="flex items-center gap-2 text-sm">
            <Checkbox
              aria-label={role}
              checked={roles.includes(role)}
              onCheckedChange={(checked) => toggle(role, checked)}
            />
            {role}
          </span>
        ))}
      </div>
      <FieldError id="device-roles-error" message={error} />
    </fieldset>
  );
}

function useSaveDevice(device: DeviceConfig | undefined, onClose: () => void) {
  const { settings, refresh } = useStation();
  const [errors, setErrors] = useState<PlacedErrors>(NO_ERRORS);
  const [busy, setBusy] = useState(false);
  const devices = settings?.devices ?? [];
  const index =
    device === undefined ? devices.length : devices.findIndex((d) => d.name === device.name);

  const send = async (draft: Draft, fields: SchemaField[]): Promise<boolean> => {
    const config = configOf(draft);
    if (device === undefined) {
      await post("/devices", config);
      return true;
    }
    const changes = changesOf(device, config, fields);
    if (Object.keys(changes).length === 0) {
      return false;
    }
    await patch(`/devices/${encodeURIComponent(device.name)}`, changes);
    return true;
  };

  const save = async (draft: Draft, fields: SchemaField[]) => {
    setBusy(true);
    setErrors(NO_ERRORS);
    try {
      if (await send(draft, fields)) {
        refresh().catch(reportError);
      }
      onClose();
    } catch (err) {
      if (err instanceof ApiError && err.status === 422) {
        setErrors(placeErrors(err, index, fields));
      } else {
        reportError(err);
      }
    } finally {
      setBusy(false);
    }
  };

  return { errors, busy, save };
}

function useDraft(device: DeviceConfig | undefined) {
  const { state } = useStation();
  const [draft, setDraft] = useState<Draft>(() =>
    draftOf(device, device === undefined ? undefined : state.devices[device.name]),
  );
  const update = (change: Partial<Draft>) => setDraft((current) => ({ ...current, ...change }));
  const chooseDriver = (kind: DeviceKind, driver: string) =>
    setDraft((current) => ({
      ...current,
      kind,
      driver,
      settings: driver === current.driver && kind === current.kind ? current.settings : {},
      roles: current.roles.filter((role) => KIND_ROLES[kind].includes(role)),
    }));
  return { draft, update, chooseDriver };
}

interface SectionProps {
  draft: Draft;
  errors: PlacedErrors;
  update: (change: Partial<Draft>) => void;
}

function OffsetFields({ draft, errors, update }: SectionProps) {
  return (
    <>
      <TextField
        id="device-az-offset"
        numeric
        label="Azimuth offset"
        value={draft.az}
        error={errors.fields["az_offset_deg"]}
        onChange={(az) => update({ az })}
      />
      <TextField
        id="device-el-offset"
        numeric
        label="Elevation offset"
        value={draft.el}
        error={errors.fields["el_offset_deg"]}
        onChange={(el) => update({ el })}
      />
    </>
  );
}

function KindFields({
  draft,
  errors,
  update,
  schema,
}: SectionProps & { schema: JsonSchema | undefined }) {
  if (draft.kind === null) {
    return null;
  }
  return (
    <>
      <RoleChecks
        kind={draft.kind}
        roles={draft.roles}
        error={errors.fields["roles"]}
        onChange={(roles) => update({ roles })}
      />
      {schema !== undefined && (
        <SchemaForm
          key={`${draft.kind}:${draft.driver}`}
          schema={schema}
          value={draft.settings}
          onChange={(next) => update({ settings: next })}
          errors={errors.settings}
        />
      )}
      {draft.kind === "rotator" && <OffsetFields draft={draft} errors={errors} update={update} />}
    </>
  );
}

interface DeviceDialogProps {
  device?: DeviceConfig | undefined;
  onClose: () => void;
}

/** Add a device, or edit one; a 422 places its messages under the fields it names. */
export function DeviceDialog({ device, onClose }: DeviceDialogProps) {
  const schemas = useSchemas();
  const { draft, update, chooseDriver } = useDraft(device);
  const { errors, busy, save } = useSaveDevice(device, onClose);
  const schema = schemaFor(schemas?.drivers, draft);
  const fields = schema === undefined ? [] : fieldsOf(schema);
  const creating = device === undefined;

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{creating ? "Add device" : `Edit ${device.name}`}</DialogTitle>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          <TextField
            id="device-name"
            label="Name"
            value={draft.name}
            error={errors.fields["name"]}
            onChange={(name) => update({ name })}
          />
          <DriverSelect
            drivers={schemas?.drivers}
            draft={draft}
            error={errors.fields["driver"]}
            onChange={chooseDriver}
          />
          <KindFields draft={draft} errors={errors} update={update} schema={schema} />
          {errors.other.map((message) => (
            <p key={message} className="text-xs text-fault">
              {message}
            </p>
          ))}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={busy || draft.name.trim() === "" || draft.kind === null}
            onClick={() => save(draft, fields)}
          >
            {creating ? "Add" : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
