import { useState } from "react";

import { post } from "@/api/client";
import type { DecoderOut, DeviceOut, SourceStatus } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { useSchedule } from "@/hooks/useSchedule";
import { useSettingsPatch } from "@/hooks/useSettingsPatch";
import { formatAge, formatUtcTime } from "@/lib/format";
import { reportError } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { useStation } from "@/store";

const DOT_COLOR: Record<string, string> = {
  connected: "bg-accent",
  connecting: "bg-muted",
  disconnected: "bg-muted",
  faulted: "bg-fault",
};

function DeviceRow({ device }: { device: DeviceOut }) {
  const { name, roles } = device.config;
  const { state, last_value: lastValue } = device.health;
  return (
    <li className="flex items-center gap-2 text-sm">
      <span
        title={`${name}: ${state}`}
        data-state={state}
        className={cn("size-2 rounded-full", DOT_COLOR[state])}
      />
      <span className="font-medium">{name}</span>
      {roles.map((role) => (
        <Badge key={role} variant="outline">
          {role}
        </Badge>
      ))}
      {lastValue !== null && <span className="num ml-auto text-muted">{lastValue}</span>}
    </li>
  );
}

function DecoderRow({ decoder }: { decoder: DecoderOut }) {
  const { name, enabled } = decoder.config;
  const { state, last_value: lastValue } = decoder.health;
  return (
    <li className="flex items-center gap-2 text-sm">
      <span
        title={`${name}: ${state}`}
        data-state={state}
        className={cn("size-2 rounded-full", DOT_COLOR[state])}
      />
      <span className="font-medium">{name}</span>
      {!enabled && <Badge variant="outline">disabled</Badge>}
      {lastValue !== null && <span className="num ml-auto text-muted">{lastValue}</span>}
    </li>
  );
}

function sourceText(source: SourceStatus, now: Date): string {
  if (source.halted) {
    return `halted: ${source.message}`;
  }
  if (source.last_error !== null) {
    return `error: ${source.last_error}`;
  }
  return source.last_ok === null ? "never run" : `ok ${formatAge(source.last_ok, now)}`;
}

function SourceRow({ source }: { source: SourceStatus }) {
  const refresh = () => {
    post(`/sources/${encodeURIComponent(source.name)}/refresh`).catch(reportError);
  };
  const failing = source.halted || source.last_error !== null;
  return (
    <li className="flex items-center gap-2 text-sm">
      <span className="font-medium">{source.name}</span>
      <span className={cn("text-muted", failing && "text-fault")}>
        · {sourceText(source, new Date())}
      </span>
      <Button variant="link" size="xs" className="ml-auto" onClick={refresh}>
        refresh
      </Button>
    </li>
  );
}

function AutoSwitch() {
  const { settings } = useStation();
  const patchSettings = useSettingsPatch();
  const { next } = useSchedule();
  const [saving, setSaving] = useState(false);
  const toggle = (auto: boolean) => {
    setSaving(true);
    patchSettings({ scheduler: { auto } })
      .catch(reportError)
      .finally(() => setSaving(false));
  };
  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center gap-2 text-sm">
        <Switch
          id="auto-switch"
          aria-label="AUTO"
          checked={settings?.scheduler.auto ?? false}
          disabled={settings === null || saving}
          onCheckedChange={toggle}
        />
        <label htmlFor="auto-switch" className="label">
          AUTO
        </label>
      </div>
      <p className="num text-sm text-muted">
        {next === null ? "Next: none" : `Next: ${next.name} ${formatUtcTime(next.aos).slice(0, 5)}`}
      </p>
    </div>
  );
}

export function StationPanel() {
  const { state } = useStation();
  const decoders = Object.values(state.decoders);
  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <h2 className="label">Station</h2>
      <AutoSwitch />
      <ul className="flex flex-col gap-2">
        {Object.values(state.devices).map((device) => (
          <DeviceRow key={device.config.name} device={device} />
        ))}
      </ul>
      <h2 className="label">Sources</h2>
      <ul className="flex flex-col gap-2">
        {Object.values(state.sources).map((source) => (
          <SourceRow key={source.name} source={source} />
        ))}
      </ul>
      {decoders.length > 0 && (
        <>
          <h2 className="label">Decoders</h2>
          <ul className="flex flex-col gap-2">
            {decoders.map((decoder) => (
              <DecoderRow key={decoder.config.name} decoder={decoder} />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
