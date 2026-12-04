import { useState } from "react";

import type { PttPolicy } from "@/api/types";
import { Choice } from "@/components/station/Choice";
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
import { useSettingsPatch } from "@/hooks/useSettingsPatch";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

const POLICIES: readonly PttPolicy[] = ["never", "manual", "auto"];

/** The PTT policy; anything but `never` asks for confirmation before it is saved. */
export function PolicyForm() {
  const { settings } = useStation();
  const patchSettings = useSettingsPatch();
  const [pending, setPending] = useState<PttPolicy | null>(null);
  const [saving, setSaving] = useState(false);

  const save = (policy: PttPolicy) => {
    setSaving(true);
    patchSettings({ ptt_policy: policy })
      .catch(reportError)
      .finally(() => setSaving(false));
  };
  const choose = (value: string) => {
    const policy = value as PttPolicy;
    if (policy === "never") {
      save(policy);
    } else {
      setPending(policy);
    }
  };

  return (
    <section className="flex flex-col gap-3 border border-border bg-panel p-3">
      <h2 className="label">PTT policy</h2>
      <Choice
        label="PTT policy"
        value={settings?.ptt_policy ?? null}
        options={POLICIES}
        disabled={settings === null || saving}
        onChange={choose}
      />
      <AlertDialog open={pending !== null} onOpenChange={(open) => !open && setPending(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              Allow keying the transmitter from the UI and command line?
            </AlertDialogTitle>
            <AlertDialogDescription>
              The policy becomes {pending}. Anyone who can reach this service can then key the
              transmitter.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={() => pending !== null && save(pending)}>
              Confirm
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
