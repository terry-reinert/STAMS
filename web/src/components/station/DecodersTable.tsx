import { useState } from "react";
import { toast } from "sonner";

import { post } from "@/api/client";
import type { DecoderConfig, DecoderOut } from "@/api/types";
import { DecoderDialog } from "@/components/station/DecoderDialog";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useSettingsPatch } from "@/hooks/useSettingsPatch";
import { reportError } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { useStation } from "@/store";

function statusText(decoder: DecoderOut | undefined): string {
  if (decoder === undefined) {
    return "not started";
  }
  const { state, message, last_value: lastValue } = decoder.health;
  const detail = message === "" ? lastValue : message;
  return detail === null ? state : `${state} · ${detail}`;
}

interface RowProps {
  config: DecoderConfig;
  decoder: DecoderOut | undefined;
  locked: boolean;
  onToggle: (enabled: boolean) => void;
  onEdit: () => void;
  onRemove: () => void;
}

function DecoderRow({ config, decoder, locked, onToggle, onEdit, onRemove }: RowProps) {
  const { refresh } = useStation();
  const { name } = config;
  const [testing, setTesting] = useState(false);
  const test = () => {
    setTesting(true);
    post<DecoderOut>(`/decoders/${encodeURIComponent(name)}/test`)
      .then((tested) => {
        toast.message(`${name}: ${statusText(tested)}`);
        return refresh();
      })
      .catch(reportError)
      .finally(() => setTesting(false));
  };
  return (
    <TableRow>
      <TableCell className="font-medium">{name}</TableCell>
      <TableCell className="text-muted">{config.driver}</TableCell>
      <TableCell>
        <Switch
          aria-label={`Enable ${name}`}
          checked={config.enabled}
          disabled={locked}
          onCheckedChange={onToggle}
        />
      </TableCell>
      <TableCell className={cn("text-muted", decoder?.health.state === "faulted" && "text-fault")}>
        {statusText(decoder)}
      </TableCell>
      <TableCell>
        <span className="flex justify-end gap-1">
          <Button size="xs" variant="outline" disabled={testing} onClick={test}>
            Test
          </Button>
          <Button size="xs" variant="outline" disabled={locked} onClick={onEdit}>
            Edit
          </Button>
          <Button size="xs" variant="outline" disabled={locked} onClick={onRemove}>
            Remove
          </Button>
        </span>
      </TableCell>
    </TableRow>
  );
}

interface ConfirmRemoveProps {
  name: string;
  open: boolean;
  onConfirm: (name: string) => void;
  onClose: () => void;
}

function ConfirmRemove({ name, open, onConfirm, onClose }: ConfirmRemoveProps) {
  const remove = () => {
    onConfirm(name);
    onClose();
  };
  return (
    <AlertDialog open={open} onOpenChange={(next) => !next && onClose()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Remove {name}?</AlertDialogTitle>
          <AlertDialogDescription>
            The decoder is disconnected and removed from the settings, with its driver settings.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction variant="destructive" onClick={remove}>
            Remove
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

type Editing = { decoder: DecoderConfig | undefined } | null;

/** Every configured decoder with its health, and the add, edit, test, and remove actions. */
export function DecodersTable() {
  const { state, settings } = useStation();
  const patchSettings = useSettingsPatch();
  const [editing, setEditing] = useState<Editing>(null);
  const [removing, setRemoving] = useState({ name: "", open: false });
  const [saving, setSaving] = useState(false);
  const decoders = settings?.decoders ?? [];
  const save = (next: DecoderConfig[]) => {
    setSaving(true);
    patchSettings({ decoders: next })
      .catch(reportError)
      .finally(() => setSaving(false));
  };
  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <div className="flex items-center">
        <h2 className="label">Decoders</h2>
        <Button size="sm" className="ml-auto" onClick={() => setEditing({ decoder: undefined })}>
          + Add decoder
        </Button>
      </div>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Name</TableHead>
            <TableHead>Driver</TableHead>
            <TableHead>Enabled</TableHead>
            <TableHead>Status</TableHead>
            <TableHead />
          </TableRow>
        </TableHeader>
        <TableBody>
          {decoders.length === 0 && (
            <TableRow>
              <TableCell colSpan={5} className="text-muted">
                No decoders configured
              </TableCell>
            </TableRow>
          )}
          {decoders.map((config) => (
            <DecoderRow
              key={config.name}
              config={config}
              decoder={state.decoders[config.name]}
              locked={saving}
              onToggle={(enabled) =>
                save(decoders.map((e) => (e.name === config.name ? { ...e, enabled } : e)))
              }
              onEdit={() => setEditing({ decoder: config })}
              onRemove={() => setRemoving({ name: config.name, open: true })}
            />
          ))}
        </TableBody>
      </Table>
      <ConfirmRemove
        name={removing.name}
        open={removing.open}
        onConfirm={(name) => save(decoders.filter((entry) => entry.name !== name))}
        onClose={() => setRemoving((current) => ({ ...current, open: false }))}
      />
      {editing !== null && (
        <DecoderDialog decoder={editing.decoder} onClose={() => setEditing(null)} />
      )}
    </section>
  );
}
