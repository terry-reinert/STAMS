import { useState } from "react";

import type { Transponder, TransponderOverride, TransponderStatus } from "@/api/types";
import { MODES } from "@/api/types";
import { draftOf, NO_MODE, overrideOf } from "@/components/satellites/transponderDraft";
import type { DraftErrors, TransponderDraft } from "@/components/satellites/transponderDraft";
import { Choice } from "@/components/station/Choice";
import { TextField } from "@/components/station/TextField";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";

const STATUSES: readonly TransponderStatus[] = ["active", "inactive", "invalid"];

interface FieldsProps {
  draft: TransponderDraft;
  errors: DraftErrors;
  update: (change: Partial<TransponderDraft>) => void;
}

const MHZ_NOTE = "MHz";

function Frequencies({ draft, errors, update }: FieldsProps) {
  const mhz = (key: keyof TransponderDraft & keyof DraftErrors, id: string, label: string) => (
    <TextField
      id={id}
      label={label}
      value={draft[key] as string}
      error={errors[key]}
      note={MHZ_NOTE}
      onChange={(value) => update({ [key]: value })}
    />
  );
  return (
    <div className="grid grid-cols-2 gap-3">
      {mhz("uplinkLow", "tp-up-low", "Uplink low")}
      {mhz("uplinkHigh", "tp-up-high", "Uplink high")}
      {mhz("downlinkLow", "tp-down-low", "Downlink low")}
      {mhz("downlinkHigh", "tp-down-high", "Downlink high")}
    </div>
  );
}

function modeOptions(current: string): string[] {
  const known: string[] = [NO_MODE, ...MODES];
  return known.includes(current) ? known : [...known, current];
}

function Modes({ draft, update }: FieldsProps) {
  return (
    <div className="grid grid-cols-2 gap-3">
      <Choice
        label="Uplink mode"
        value={draft.uplinkMode}
        options={modeOptions(draft.uplinkMode)}
        onChange={(uplinkMode) => update({ uplinkMode })}
      />
      <Choice
        label="Downlink mode"
        value={draft.downlinkMode}
        options={modeOptions(draft.downlinkMode)}
        onChange={(downlinkMode) => update({ downlinkMode })}
      />
    </div>
  );
}

function Numbers({ draft, errors, update }: FieldsProps) {
  const field = (key: keyof DraftErrors, id: string, label: string) => (
    <TextField
      id={id}
      label={label}
      numeric
      value={draft[key] as string}
      error={errors[key]}
      onChange={(value) => update({ [key]: value })}
    />
  );
  return (
    <div className="grid grid-cols-2 gap-3">
      {field("subtone", "tp-subtone", "Subtone (Hz)")}
      {field("retuneThreshold", "tp-retune", "Retune threshold (Hz)")}
      {field("calDown", "tp-cal-down", "Downlink calibration (Hz)")}
      {field("calUp", "tp-cal-up", "Uplink calibration (Hz)")}
    </div>
  );
}

function Flags({ draft, update }: FieldsProps) {
  return (
    <div className="grid grid-cols-2 items-end gap-3">
      <Choice
        label="Status"
        value={draft.status}
        options={STATUSES}
        onChange={(status) => update({ status: status as TransponderStatus })}
      />
      <span className="flex items-center gap-2 text-sm">
        <Checkbox
          id="tp-inverting"
          checked={draft.inverting}
          onCheckedChange={(inverting) => update({ inverting })}
        />
        <Label htmlFor="tp-inverting">Inverting</Label>
      </span>
    </div>
  );
}

interface TransponderDialogProps {
  transponder: Transponder;
  override?: TransponderOverride | undefined;
  /** Called with the new override, or `null` to clear the transponder's override. */
  onApply: (override: TransponderOverride | null) => void;
  onClose: () => void;
}

/** Edit one transponder's override; nothing is saved until the satellite is saved. */
export function TransponderDialog({
  transponder,
  override,
  onApply,
  onClose,
}: TransponderDialogProps) {
  const [draft, setDraft] = useState(() => draftOf(transponder, override));
  const [errors, setErrors] = useState<DraftErrors>({});
  const update = (change: Partial<TransponderDraft>) =>
    setDraft((current) => ({ ...current, ...change }));
  const apply = () => {
    const result = overrideOf(transponder, override, draft);
    if ("errors" in result) {
      setErrors(result.errors);
      return;
    }
    onApply(result.override);
    onClose();
  };
  const fields = { draft, errors, update };
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Edit {transponder.description}</DialogTitle>
        </DialogHeader>
        <TextField
          id="tp-description"
          label="Description"
          value={draft.description}
          error={undefined}
          onChange={(description) => update({ description })}
        />
        <Frequencies {...fields} />
        <Modes {...fields} />
        <Flags {...fields} />
        <TextField
          id="tp-callsign"
          label="Callsign"
          value={draft.callsign}
          error={undefined}
          onChange={(callsign) => update({ callsign })}
        />
        <Numbers {...fields} />
        <DialogFooter>
          {override !== undefined && (
            <Button
              variant="outline"
              onClick={() => {
                onApply(null);
                onClose();
              }}
            >
              Clear override
            </Button>
          )}
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={apply}>Apply</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
