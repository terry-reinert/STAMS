import { useState } from "react";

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
import { fieldsOf, settingKey } from "@/lib/schema";
import { reportUnplaced } from "@/lib/toast";
import { useStation } from "@/store";

function useSaveSource(source: SourceConfig, names: readonly string[], onClose: () => void) {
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
      const prefix = `sources[${index}].settings`;
      setErrors(reportUnplaced(err, (field) => settingKey(field, prefix, names)));
    } finally {
      setBusy(false);
    }
  };

  return { errors, busy, ready: index >= 0, save };
}

function sourceSchema(schemas: ReturnType<typeof useSchemas>, name: string) {
  return schemas?.sources.element_sources[name] ?? schemas?.sources.transponder_sources[name];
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
  const schema = sourceSchema(schemas, source.name);
  const names = schema === undefined ? [] : fieldsOf(schema).map((field) => field.name);
  const { errors, busy, ready, save } = useSaveSource(source, names, onClose);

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
