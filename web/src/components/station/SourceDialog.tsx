import { useState } from "react";

import { ApiError } from "@/api/client";
import type { SourceConfig } from "@/api/types";
import { SchemaForm } from "@/components/station/SchemaForm";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useSchemas } from "@/hooks/useSchemas";
import { useSettingsPatch } from "@/hooks/useSettingsPatch";
import { fieldErrorsByPath } from "@/lib/schema";
import type { JsonSchema } from "@/lib/schema";
import { reportError } from "@/lib/toast";
import { useStation } from "@/store";

function useSaveSource(source: SourceConfig, onClose: () => void) {
  const { settings } = useStation();
  const patchSettings = useSettingsPatch();
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const sources = settings?.sources ?? [];
  const index = sources.findIndex((candidate) => candidate.name === source.name);

  const save = async (values: Record<string, unknown>) => {
    setBusy(true);
    setErrors({});
    const next = sources.map((entry) =>
      entry.name === source.name ? { ...entry, settings: values } : entry,
    );
    try {
      await patchSettings({ sources: next });
      onClose();
    } catch (err) {
      const placed =
        err instanceof ApiError ? fieldErrorsByPath(err, `sources[${index}].settings`) : {};
      if (Object.keys(placed).length > 0) {
        setErrors(placed);
      } else {
        reportError(err);
      }
    } finally {
      setBusy(false);
    }
  };

  return { errors, busy, ready: index >= 0, save };
}

interface SourceDialogProps {
  source: SourceConfig;
  onClose: () => void;
}

/** Edit one source's settings; the full sources list is saved with the change. */
export function SourceDialog({ source, onClose }: SourceDialogProps) {
  const schemas = useSchemas();
  const [values, setValues] = useState(source.settings);
  const [valid, setValid] = useState(true);
  const { errors, busy, ready, save } = useSaveSource(source, onClose);
  const schema: JsonSchema | undefined =
    schemas?.sources.element_sources[source.name] ??
    schemas?.sources.transponder_sources[source.name];

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Edit {source.name}</DialogTitle>
        </DialogHeader>
        {schema !== undefined && (
          <SchemaForm
            schema={schema}
            value={values}
            onChange={setValues}
            errors={errors}
            onValidityChange={setValid}
          />
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={busy || !valid || schema === undefined || !ready}
            onClick={() => save(values)}
          >
            Save
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
