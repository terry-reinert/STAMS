import { useState } from "react";

import { post } from "@/api/client";
import type { SourceConfig, SourceStatus } from "@/api/types";
import { SourceDialog } from "@/components/station/SourceDialog";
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
import { formatAge, formatDuration } from "@/lib/format";
import { reportError } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { useStation } from "@/store";

function statusText(status: SourceStatus | undefined): string {
  if (status === undefined) {
    return "never run";
  }
  if (status.halted) {
    return `halted: ${status.message}`;
  }
  if (status.last_error !== null) {
    return `error: ${status.last_error}`;
  }
  return status.last_ok === null ? "never run" : `ok ${formatAge(status.last_ok, new Date())}`;
}

function sourcePath(name: string, action: string): string {
  return `/sources/${encodeURIComponent(name)}/${action}`;
}

interface RowProps {
  config: SourceConfig;
  status: SourceStatus | undefined;
  locked: boolean;
  onToggle: (enabled: boolean) => void;
  onEdit: () => void;
}

function SourceRow({ config, status, locked, onToggle, onEdit }: RowProps) {
  const { name } = config;
  const run = (action: string) => {
    post(sourcePath(name, action)).catch(reportError);
  };
  return (
    <TableRow>
      <TableCell className="font-medium">{name}</TableCell>
      <TableCell>
        <Switch
          aria-label={`Enable ${name}`}
          checked={config.enabled}
          disabled={locked}
          onCheckedChange={onToggle}
        />
      </TableCell>
      <TableCell className="num text-muted">
        {status === undefined || status.interval_s === 0 ? "-" : formatDuration(status.interval_s)}
      </TableCell>
      <TableCell className={cn("text-muted", status?.halted === true && "text-fault")}>
        {statusText(status)}
      </TableCell>
      <TableCell>
        <span className="flex gap-1">
          <Button size="sm" variant="outline" onClick={() => run("refresh")}>
            Refresh
          </Button>
          {status?.halted === true && (
            <Button size="sm" variant="outline" onClick={() => run("clear")}>
              Clear halt
            </Button>
          )}
          <Button size="sm" variant="outline" disabled={locked} onClick={onEdit}>
            Edit
          </Button>
        </span>
      </TableCell>
    </TableRow>
  );
}

/** One row per configured source: enable switch, status, refresh, clear halt, and settings. */
export function SourcesTable() {
  const { state, settings } = useStation();
  const patchSettings = useSettingsPatch();
  const [editing, setEditing] = useState<SourceConfig | null>(null);
  const [saving, setSaving] = useState(false);
  const sources = settings?.sources ?? [];
  const toggle = (name: string, enabled: boolean) => {
    const next = sources.map((entry) => (entry.name === name ? { ...entry, enabled } : entry));
    setSaving(true);
    patchSettings({ sources: next })
      .catch(reportError)
      .finally(() => setSaving(false));
  };
  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <h2 className="label">Sources</h2>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Name</TableHead>
            <TableHead>Enabled</TableHead>
            <TableHead>Interval</TableHead>
            <TableHead>Status</TableHead>
            <TableHead />
          </TableRow>
        </TableHeader>
        <TableBody>
          {sources.map((config) => (
            <SourceRow
              key={config.name}
              config={config}
              status={state.sources[config.name]}
              locked={saving}
              onToggle={(enabled) => toggle(config.name, enabled)}
              onEdit={() => setEditing(config)}
            />
          ))}
        </TableBody>
      </Table>
      {editing !== null && <SourceDialog source={editing} onClose={() => setEditing(null)} />}
    </section>
  );
}
