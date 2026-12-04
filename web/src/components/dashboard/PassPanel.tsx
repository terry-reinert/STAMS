import { useEffect, useState } from "react";
import { toast } from "sonner";

import { get, post } from "@/api/client";
import { ACTIVE_STATES } from "@/api/types";
import type {
  Pass,
  Role,
  SatelliteOut,
  ScheduledPass,
  ScheduleStatus,
  Selection,
} from "@/api/types";
import { SkyPlot } from "@/components/dashboard/SkyPlot";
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { usePassPath } from "@/hooks/usePassPath";
import { formatCountdown, formatUtcTime } from "@/lib/format";
import { reportError } from "@/lib/toast";
import { useStation, useTrack } from "@/store";

interface PassPanelProps {
  pass: Pass;
  satellite: SatelliteOut | undefined;
  scheduled?: ScheduledPass | undefined;
}

const hm = (iso: string): string => formatUtcTime(iso).slice(0, 5);

interface SelectionResult {
  selection: Selection | null;
  failure: string | null;
}

type Loaded = { key: string; selection: Selection | null; failure: string | null };

function useSelection(noradId: number, transponder: string | null): SelectionResult {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const key = `${noradId}|${transponder}`;
  useEffect(() => {
    if (transponder === null) {
      return;
    }
    let current = true;
    get<Selection>(`/roles/selection/${noradId}?transponder=${encodeURIComponent(transponder)}`)
      .then((selection) => current && setLoaded({ key, selection, failure: null }))
      .catch((err: unknown) => {
        if (current) {
          const failure = err instanceof Error ? err.message : String(err);
          setLoaded({ key, selection: null, failure });
        }
      });
    return () => {
      current = false;
    };
  }, [noradId, transponder, key]);
  return loaded !== null && loaded.key === key ? loaded : { selection: null, failure: null };
}

function useNow(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

function Title({ pass }: { pass: Pass }) {
  const now = useNow();
  const seconds = (new Date(pass.aos).getTime() - now.getTime()) / 1000;
  return (
    <h2 className="text-base font-medium">
      {pass.name} · {seconds > 0 ? `AOS in ${formatCountdown(seconds)}` : "in progress"}
    </h2>
  );
}

const ASSIGNMENTS: { label: string; role: Role; pick: (selection: Selection) => string | null }[] =
  [
    { label: "DN", role: "downlink", pick: (selection) => selection.downlink_primary },
    { label: "UP", role: "uplink", pick: (selection) => selection.uplink },
    { label: "ROT", role: "rotator", pick: (selection) => selection.rotator },
  ];

interface AssignmentsProps {
  result: SelectionResult;
  hasTransponder: boolean;
}

function Assignments({ result, hasTransponder }: AssignmentsProps) {
  const { selection, failure } = result;
  if (!hasTransponder) {
    return <p className="text-sm text-muted">This satellite has no transponder to tune.</p>;
  }
  if (failure !== null) {
    return <p className="text-sm text-fault">{failure}</p>;
  }
  if (selection === null) {
    return <p className="text-sm text-muted">Choosing devices…</p>;
  }
  return (
    <ul className="num flex flex-col gap-1 text-sm">
      {ASSIGNMENTS.map(({ label, role, pick }) => (
        <li key={role}>
          <span>{`${label} → ${pick(selection) ?? "none"}`}</span>
          {selection.reasons
            .filter((reason) => reason.role === role)
            .map((reason) => (
              <span key={reason.text} className="ml-2 text-muted">
                {reason.text}
              </span>
            ))}
        </li>
      ))}
    </ul>
  );
}

interface TransponderSelectProps {
  satellite: SatelliteOut;
  value: string | null;
  onChange: (uuid: string) => void;
}

function TransponderSelect({ satellite, value, onChange }: TransponderSelectProps) {
  const items = satellite.transponders.map((transponder) => ({
    value: transponder.uuid,
    label:
      transponder.status === "active"
        ? transponder.description
        : `${transponder.description} (${transponder.status})`,
  }));
  return (
    <Select
      key={items.map((item) => item.value).join("|")}
      value={value}
      items={items}
      onValueChange={(next) => next !== null && onChange(next)}
    >
      <SelectTrigger aria-label="Transponder" className="w-full">
        <SelectValue placeholder="No transponder" />
      </SelectTrigger>
      <SelectContent>
        {items.map((item) => (
          <SelectItem key={item.value} value={item.value}>
            {item.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

const NOT_TRACKABLE =
  "Not trackable: the satellite needs an element set and an active transponder.";

function useRunner(): { busy: boolean; run: (action: () => Promise<void>) => void } {
  const [busy, setBusy] = useState(false);
  const run = (action: () => Promise<void>) => {
    setBusy(true);
    action()
      .catch(reportError)
      .finally(() => setBusy(false));
  };
  return { busy, run };
}

function PreemptDialog({
  name,
  open,
  onClose,
  onPreempt,
}: {
  name: string;
  open: boolean;
  onClose: () => void;
  onPreempt: () => void;
}) {
  return (
    <AlertDialog open={open} onOpenChange={(next) => !next && onClose()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Cut the running pass short?</AlertDialogTitle>
          <AlertDialogDescription>
            The automatic pass of {name} will be stopped and recorded as preempted.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction variant="destructive" onClick={onPreempt}>
            Preempt
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

function ScheduleButton({ pass, scheduled }: { pass: Pass; scheduled: ScheduledPass | undefined }) {
  const { busy, run } = useRunner();
  const forced = scheduled?.status === "forced";
  const locked = scheduled?.status === "running" || scheduled?.status === "done";
  const toggle = () =>
    run(async () => {
      await post("/schedule/force", { norad_id: pass.norad_id, aos: pass.aos, forced: !forced });
      toast.success(forced ? "Pass unscheduled" : "Pass scheduled");
    });
  return (
    <Button variant="outline" disabled={busy || !pass.trackable || locked} onClick={toggle}>
      {forced ? "Unschedule" : "Schedule"}
    </Button>
  );
}

function statusText(scheduled: ScheduledPass | undefined, manualRunning: boolean): string | null {
  if (scheduled === undefined) {
    return null;
  }
  const { status, reason } = scheduled;
  const texts: Partial<Record<ScheduleStatus, string | null>> = {
    queued: "Queued",
    forced: manualRunning ? "Forced: waits for the manual track" : "Forced",
    skipped: `Skipped: ${reason ?? "no reason given"}`,
    candidate: reason === null ? null : `Not queued: ${reason}`,
  };
  return texts[status] ?? null;
}

function StatusLine({ scheduled }: { scheduled: ScheduledPass | undefined }) {
  const track = useTrack();
  const manualRunning =
    track !== null && ACTIVE_STATES.has(track.state) && track.origin === "manual";
  const text = statusText(scheduled, manualRunning);
  return text === null ? null : <p className="text-sm text-muted">{text}</p>;
}

interface ActionsProps {
  pass: Pass;
  transponder: string | null;
  scheduled: ScheduledPass | undefined;
}

function Actions({ pass, transponder, scheduled }: ActionsProps) {
  const { refresh } = useStation();
  const track = useTrack();
  const { busy, run } = useRunner();
  const [confirming, setConfirming] = useState<string | null>(null);
  const running = track !== null && ACTIVE_STATES.has(track.state);
  const body = { norad_id: pass.norad_id, aos: pass.aos, transponder };

  const start = (preempt: boolean) =>
    run(async () => {
      await post("/track", preempt ? { ...body, preempt } : body);
      await refresh();
    });
  const preposition = () =>
    run(async () => {
      await post("/track/preposition", { norad_id: pass.norad_id, aos: pass.aos });
      toast.success("Rotator pre-positioned");
    });
  const clickStart = () => (running ? setConfirming(track.name ?? "") : start(false));

  return (
    <div className="flex flex-col gap-2">
      {!pass.trackable && <p className="text-sm text-muted">{NOT_TRACKABLE}</p>}
      <div className="flex gap-2">
        <Button
          disabled={busy || !pass.trackable || (running && track.origin === "manual")}
          onClick={clickStart}
        >
          Start tracking
        </Button>
        <Button variant="outline" disabled={busy} onClick={preposition}>
          Pre-position
        </Button>
        <ScheduleButton pass={pass} scheduled={scheduled} />
      </div>
      <PreemptDialog
        name={confirming ?? ""}
        open={confirming !== null}
        onClose={() => setConfirming(null)}
        onPreempt={() => {
          setConfirming(null);
          start(true);
        }}
      />
    </div>
  );
}

export function PassPanel({ pass, satellite, scheduled }: PassPanelProps) {
  const [chosen, setChosen] = useState<string | null>(null);
  const stillThere =
    chosen !== null &&
    (satellite === undefined || satellite.transponders.some((entry) => entry.uuid === chosen));
  const transponder = stillThere ? chosen : pass.transponder_uuid;
  const path = usePassPath(pass.norad_id, pass.aos);
  const result = useSelection(pass.norad_id, transponder);
  return (
    <section className="flex flex-col gap-4 border border-border bg-panel p-4">
      <Title pass={pass} />
      <StatusLine scheduled={scheduled} />
      <div className="flex justify-center">
        <SkyPlot path={path} />
      </div>
      <p className="num text-center text-sm">
        {`AOS ${hm(pass.aos)} az ${Math.round(pass.aos_azimuth_deg)}° · MAX ${hm(pass.max_time)} el ${Math.round(pass.max_elevation_deg)}° · LOS ${hm(pass.los)} az ${Math.round(pass.los_azimuth_deg)}°`}
      </p>
      {satellite !== undefined && (
        <TransponderSelect satellite={satellite} value={transponder} onChange={setChosen} />
      )}
      <Assignments result={result} hasTransponder={transponder !== null} />
      <Actions pass={pass} transponder={transponder} scheduled={scheduled} />
    </section>
  );
}
