import { useEffect, useState } from "react";
import { toast } from "sonner";

import { get, post } from "@/api/client";
import type { Pass, Role, SatelliteOut, Selection } from "@/api/types";
import { SkyPlot } from "@/components/dashboard/SkyPlot";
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
import { useStation } from "@/store";

interface PassPanelProps {
  pass: Pass;
  satellite: SatelliteOut | undefined;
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
      value={value}
      items={items}
      onValueChange={(next, details) => {
        if (next !== null && details.reason !== "none") {
          onChange(next);
        }
      }}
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

function Actions({ pass, transponder }: { pass: Pass; transponder: string | null }) {
  const { refresh } = useStation();
  const [busy, setBusy] = useState(false);
  const body = { norad_id: pass.norad_id, aos: pass.aos, transponder };

  const run = (action: () => Promise<void>) => {
    setBusy(true);
    action()
      .catch(reportError)
      .finally(() => setBusy(false));
  };
  const start = () =>
    run(async () => {
      await post("/track", body);
      await refresh();
    });
  const preposition = () =>
    run(async () => {
      await post("/track/preposition", { norad_id: pass.norad_id, aos: pass.aos });
      toast.success("Rotator pre-positioned");
    });

  return (
    <div className="flex flex-col gap-2">
      {!pass.trackable && <p className="text-sm text-muted">{NOT_TRACKABLE}</p>}
      <div className="flex gap-2">
        <Button disabled={busy || !pass.trackable} onClick={start}>
          Start tracking
        </Button>
        <Button variant="outline" disabled={busy} onClick={preposition}>
          Pre-position
        </Button>
      </div>
    </div>
  );
}

export function PassPanel({ pass, satellite }: PassPanelProps) {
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
      <Actions pass={pass} transponder={transponder} />
    </section>
  );
}
