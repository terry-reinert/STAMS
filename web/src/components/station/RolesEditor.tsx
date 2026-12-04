import { useState } from "react";

import { put } from "@/api/client";
import { ROLES } from "@/api/types";
import type { DeviceOut, Role, RolesConfig } from "@/api/types";
import { Choice } from "@/components/station/Choice";
import { Button } from "@/components/ui/button";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

type Preference = Record<Role, string[]>;

function moved(list: string[], index: number, offset: number): string[] {
  const target = index + offset;
  const next = [...list];
  const [item] = next.splice(index, 1);
  if (item === undefined || target < 0 || target > next.length) {
    return list;
  }
  next.splice(target, 0, item);
  return next;
}

interface RoleListProps {
  role: Role;
  names: string[];
  devices: DeviceOut[];
  locked: boolean;
  onChange: (names: string[]) => void;
}

function RoleList({ role, names, devices, locked, onChange }: RoleListProps) {
  const addable = devices
    .filter((device) => device.config.roles.includes(role) && !names.includes(device.config.name))
    .map((device) => device.config.name);
  return (
    <div className="flex flex-col gap-1">
      <h3 className="label">{role}</h3>
      <ol className="flex flex-col gap-1">
        {names.map((name, index) => (
          <li key={name} className="flex items-center gap-1 text-sm">
            <span className="num w-5 text-muted">{index + 1}</span>
            <span className="font-medium">{name}</span>
            <span className="ml-auto flex gap-1">
              <Button
                size="icon-xs"
                variant="ghost"
                aria-label={`Move ${name} up in ${role}`}
                disabled={locked || index === 0}
                onClick={() => onChange(moved(names, index, -1))}
              >
                ↑
              </Button>
              <Button
                size="icon-xs"
                variant="ghost"
                aria-label={`Move ${name} down in ${role}`}
                disabled={locked || index === names.length - 1}
                onClick={() => onChange(moved(names, index, 1))}
              >
                ↓
              </Button>
              <Button
                size="icon-xs"
                variant="ghost"
                aria-label={`Remove ${name} from ${role}`}
                disabled={locked}
                onClick={() => onChange(names.filter((held) => held !== name))}
              >
                ×
              </Button>
            </span>
          </li>
        ))}
      </ol>
      <Choice
        label={`Add ${role} device`}
        value={null}
        options={addable}
        placeholder="add"
        disabled={locked}
        onChange={(name) => onChange([...names, name])}
      />
    </div>
  );
}

/** The preferred device order for each role, saved on every change. */
export function RolesEditor() {
  const { state, settings, reloadSettings } = useStation();
  const [saving, setSaving] = useState(false);
  const stored = settings?.roles.preference ?? {};
  const preference: Preference = {
    uplink: stored.uplink ?? [],
    downlink: stored.downlink ?? [],
    rotator: stored.rotator ?? [],
  };
  const devices = Object.values(state.devices);
  const save = (role: Role, names: string[]) => {
    const roles: RolesConfig = { preference: { ...preference, [role]: names } };
    setSaving(true);
    put("/roles", roles)
      .then(() => reloadSettings())
      .catch(reportError)
      .finally(() => setSaving(false));
  };
  return (
    <section className="flex flex-col gap-4 border border-border bg-panel p-3">
      <h2 className="label">Role preference</h2>
      {ROLES.map((role) => (
        <RoleList
          key={role}
          role={role}
          names={preference[role]}
          devices={devices}
          locked={saving || settings === null}
          onChange={(names) => save(role, names)}
        />
      ))}
    </section>
  );
}
