import { useState } from "react";
import { toast } from "sonner";

import { del, post } from "@/api/client";
import type { DeviceConfig, DeviceHealth, DeviceOut } from "@/api/types";
import { DeviceDialog } from "@/components/station/DeviceDialog";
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
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { reportError } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { useStation } from "@/store";

const DOT_COLOR: Record<string, string> = {
  connected: "bg-accent",
  connecting: "bg-muted",
  disconnected: "bg-muted",
  faulted: "bg-fault",
};

function devicePath(name: string, action = ""): string {
  return `/devices/${encodeURIComponent(name)}${action === "" ? "" : `/${action}`}`;
}

interface RowProps {
  device: DeviceOut;
  onEdit: (config: DeviceConfig) => void;
  onDelete: (name: string) => void;
}

function DeviceRow({ device, onEdit, onDelete }: RowProps) {
  const { refresh } = useStation();
  const { name, driver, roles } = device.config;
  const { state, message } = device.health;
  const [testing, setTesting] = useState(false);
  const test = () => {
    setTesting(true);
    post<DeviceHealth>(devicePath(name, "test"))
      .then((health) => {
        toast.message([`${name}:`, health.state, health.message].filter(Boolean).join(" "));
        return refresh();
      })
      .catch(reportError)
      .finally(() => setTesting(false));
  };
  return (
    <TableRow>
      <TableCell className="font-medium">{name}</TableCell>
      <TableCell className="text-muted">{driver}</TableCell>
      <TableCell>
        <span className="flex items-center gap-2">
          <span
            title={state}
            data-state={state}
            className={cn("size-2 shrink-0 rounded-full", DOT_COLOR[state])}
          />
          <span className={cn("text-muted", state === "faulted" && "text-fault")}>
            {message === "" ? state : message}
          </span>
        </span>
      </TableCell>
      <TableCell>
        <span className="flex gap-1">
          {roles.map((role) => (
            <Badge key={role} variant="outline">
              {role}
            </Badge>
          ))}
        </span>
      </TableCell>
      <TableCell>
        <span className="flex justify-end gap-1">
          <Button size="xs" variant="outline" onClick={() => onEdit(device.config)}>
            Edit
          </Button>
          <Button size="xs" variant="outline" disabled={testing} onClick={test}>
            Test
          </Button>
          <Button size="xs" variant="outline" onClick={() => onDelete(name)}>
            Delete
          </Button>
        </span>
      </TableCell>
    </TableRow>
  );
}

function ConfirmDelete({ name, onClose }: { name: string | null; onClose: () => void }) {
  const { refresh } = useStation();
  const remove = () => {
    if (name === null) {
      return;
    }
    onClose();
    del(devicePath(name))
      .then(() => refresh())
      .catch(reportError);
  };
  return (
    <AlertDialog open={name !== null} onOpenChange={(open) => !open && onClose()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Delete {name}?</AlertDialogTitle>
          <AlertDialogDescription>
            The device is disconnected and removed from the settings. A device still named in a role
            preference or a satellite override is kept until it is removed there.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction variant="destructive" onClick={remove}>
            Delete
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

type Editing = { device: DeviceConfig | undefined } | null;

/** Every device with its connection and roles, and the add, edit, test, and delete actions. */
export function DeviceTable() {
  const { state } = useStation();
  const [editing, setEditing] = useState<Editing>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <div className="flex items-center">
        <h2 className="label">Devices</h2>
        <Button size="sm" className="ml-auto" onClick={() => setEditing({ device: undefined })}>
          + Add device
        </Button>
      </div>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Name</TableHead>
            <TableHead>Driver</TableHead>
            <TableHead>Connection</TableHead>
            <TableHead>Roles</TableHead>
            <TableHead />
          </TableRow>
        </TableHeader>
        <TableBody>
          {Object.values(state.devices).map((device) => (
            <DeviceRow
              key={device.config.name}
              device={device}
              onEdit={(config) => setEditing({ device: config })}
              onDelete={setDeleting}
            />
          ))}
        </TableBody>
      </Table>
      {editing !== null && (
        <DeviceDialog device={editing.device} onClose={() => setEditing(null)} />
      )}
      <ConfirmDelete name={deleting} onClose={() => setDeleting(null)} />
    </section>
  );
}
