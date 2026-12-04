import { useState } from "react";
import type { Dispatch, SetStateAction } from "react";

import { ApiError } from "@/api/client";
import type { DecoderConfig } from "@/api/types";
import {
  draftOf,
  duplicateName,
  NO_ERRORS,
  placeErrors,
  withDraft,
} from "@/components/station/decoderDraft";
import type { Draft, PlacedErrors } from "@/components/station/decoderDraft";
import { SchemaForm } from "@/components/station/SchemaForm";
import { FieldError, TextField } from "@/components/station/TextField";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useSchemas } from "@/hooks/useSchemas";
import type { DecoderSchemas } from "@/hooks/useSchemas";
import { useSettingsPatch } from "@/hooks/useSettingsPatch";
import { fieldsOf } from "@/lib/schema";
import type { SchemaField } from "@/lib/schema";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

interface DriverSelectProps {
  drivers: string[];
  value: string;
  error: string | undefined;
  onChange: (driver: string) => void;
}

function DriverSelect({ drivers, value, error, onChange }: DriverSelectProps) {
  const items = drivers.map((name) => ({ value: name, label: name }));
  return (
    <div className="flex flex-col gap-1">
      <Label>Driver</Label>
      <Select
        value={value === "" ? null : value}
        items={items}
        onValueChange={(next) => next !== null && onChange(next)}
      >
        <SelectTrigger
          aria-label="Driver"
          aria-describedby={error === undefined ? undefined : "decoder-driver-error"}
          className="w-full"
        >
          <SelectValue placeholder="Choose a driver" />
        </SelectTrigger>
        <SelectContent>
          {drivers.map((name) => (
            <SelectItem key={name} value={name}>
              {name}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <FieldError id="decoder-driver-error" message={error} />
    </div>
  );
}

function useSaveDecoder(decoder: DecoderConfig | undefined, onClose: () => void) {
  const { settings } = useStation();
  const patchSettings = useSettingsPatch();
  const [errors, setErrors] = useState<PlacedErrors>(NO_ERRORS);
  const [busy, setBusy] = useState(false);
  const decoders = settings?.decoders ?? [];
  const found = decoders.findIndex((entry) => entry.name === decoder?.name);
  const index = decoder === undefined ? decoders.length : found;

  const save = async (draft: Draft, fields: SchemaField[]) => {
    setBusy(true);
    setErrors(NO_ERRORS);
    try {
      await patchSettings({ decoders: withDraft(decoders, decoder, draft) });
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

  return { errors, busy, decoders, ready: decoder === undefined || found >= 0, save };
}

function isSavable(draft: Draft, others: boolean[]): boolean {
  return draft.name.trim() !== "" && draft.driver !== "" && others.every(Boolean);
}

interface FieldsProps {
  draft: Draft;
  setDraft: Dispatch<SetStateAction<Draft>>;
  drivers: DecoderSchemas;
  errors: PlacedErrors;
  nameError: string | undefined;
  onValidityChange: (valid: boolean) => void;
}

function DecoderFields({
  draft,
  setDraft,
  drivers,
  errors,
  nameError,
  onValidityChange,
}: FieldsProps) {
  const schema = drivers[draft.driver];
  const chooseDriver = (driver: string) => {
    onValidityChange(true);
    setDraft((current) => ({
      ...current,
      driver,
      settings: driver === current.driver ? current.settings : {},
    }));
  };
  return (
    <div className="flex flex-col gap-3">
      <TextField
        id="decoder-name"
        label="Name"
        value={draft.name}
        error={nameError ?? errors.fields["name"]}
        onChange={(name) => setDraft((current) => ({ ...current, name }))}
      />
      <DriverSelect
        drivers={Object.keys(drivers)}
        value={draft.driver}
        error={errors.fields["driver"]}
        onChange={chooseDriver}
      />
      {schema !== undefined && (
        <SchemaForm
          key={draft.driver}
          schema={schema}
          value={draft.settings}
          onChange={(settings) => setDraft((current) => ({ ...current, settings }))}
          errors={errors.settings}
          onValidityChange={onValidityChange}
        />
      )}
      {errors.other.map((message) => (
        <p key={message} className="text-xs text-fault">
          {message}
        </p>
      ))}
    </div>
  );
}

interface DecoderDialogProps {
  decoder?: DecoderConfig | undefined;
  onClose: () => void;
}

/** Add a decoder, or edit one; the whole decoders list is saved and a 422 lands on its field. */
export function DecoderDialog({ decoder, onClose }: DecoderDialogProps) {
  const schemas = useSchemas();
  const [draft, setDraft] = useState<Draft>(() => draftOf(decoder));
  const [formValid, setFormValid] = useState(true);
  const { errors, busy, decoders, ready, save } = useSaveDecoder(decoder, onClose);
  const drivers = schemas.decoders ?? {};
  const schema = drivers[draft.driver];
  const fields = schema === undefined ? [] : fieldsOf(schema);
  const creating = decoder === undefined;
  const duplicate = duplicateName(decoders, decoder, draft.name);
  const canSave = isSavable(draft, [ready, formValid, duplicate === undefined]);

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{creating ? "Add decoder" : `Edit ${decoder.name}`}</DialogTitle>
        </DialogHeader>
        <DecoderFields
          draft={draft}
          setDraft={setDraft}
          drivers={drivers}
          errors={errors}
          nameError={duplicate}
          onValidityChange={setFormValid}
        />
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button disabled={busy || !canSave} onClick={() => save(draft, fields)}>
            {creating ? "Add" : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
