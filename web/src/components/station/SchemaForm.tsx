import { useId, useState } from "react";

import { Choice } from "@/components/station/Choice";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { fieldsOf } from "@/lib/schema";
import type { JsonSchema, SchemaField } from "@/lib/schema";

type Settings = Record<string, unknown>;

interface ControlProps {
  id: string;
  field: SchemaField;
  value: unknown;
  onChange: (next: unknown) => void;
  describedBy: string | undefined;
  onValidityChange: (valid: boolean) => void;
}

function shownDefault(field: SchemaField): string | undefined {
  if (field.default === undefined || field.default === null) {
    return undefined;
  }
  return typeof field.default === "string" ? field.default : JSON.stringify(field.default);
}

function TextControl({ id, field, value, onChange, describedBy }: ControlProps) {
  const numeric = field.kind === "integer" || field.kind === "number";
  const shown = typeof value === "string" || typeof value === "number" ? String(value) : "";
  const parse = (text: string): unknown => {
    if (text === "") {
      return undefined;
    }
    return numeric ? Number(text) : text;
  };
  return (
    <Input
      id={id}
      type={numeric ? "number" : "text"}
      step={field.kind === "integer" ? 1 : "any"}
      required={field.required}
      value={shown}
      placeholder={shownDefault(field)}
      aria-describedby={describedBy}
      onChange={(event) => onChange(parse(event.target.value))}
    />
  );
}

function JsonControl({ id, field, value, onChange, describedBy, onValidityChange }: ControlProps) {
  const [text, setText] = useState(value === undefined ? "" : JSON.stringify(value));
  const [invalid, setInvalid] = useState(false);
  const invalidId = `${id}-invalid`;
  const markInvalid = (next: boolean) => {
    setInvalid(next);
    onValidityChange(!next);
  };
  const update = (next: string) => {
    setText(next);
    if (next.trim() === "") {
      markInvalid(false);
      onChange(undefined);
      return;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(next);
    } catch {
      markInvalid(true);
      return;
    }
    markInvalid(false);
    onChange(parsed);
  };
  const ids = [describedBy, invalid ? invalidId : undefined].filter(Boolean).join(" ");
  return (
    <>
      <Textarea
        id={id}
        className="num"
        value={text}
        placeholder={shownDefault(field)}
        aria-invalid={invalid}
        aria-describedby={ids === "" ? undefined : ids}
        onChange={(event) => update(event.target.value)}
      />
      {invalid && (
        <p id={invalidId} className="text-xs text-fault">
          invalid JSON
        </p>
      )}
    </>
  );
}

function FieldControl(props: ControlProps) {
  const { id, field, value, onChange, describedBy } = props;
  switch (field.kind) {
    case "boolean":
      return (
        <Switch
          id={id}
          aria-label={field.title}
          aria-describedby={describedBy}
          checked={typeof value === "boolean" ? value : field.default === true}
          onCheckedChange={(checked) => onChange(checked)}
        />
      );
    case "enum":
      return (
        <Choice
          id={id}
          label={field.title}
          value={typeof value === "string" ? value : (shownDefault(field) ?? null)}
          options={field.options ?? []}
          onChange={onChange}
          describedBy={describedBy}
        />
      );
    case "json":
      return <JsonControl {...props} />;
    default:
      return <TextControl {...props} />;
  }
}

interface RowProps {
  field: SchemaField;
  value: unknown;
  error: string | undefined;
  onChange: (next: unknown) => void;
  onValidityChange: (valid: boolean) => void;
}

function FieldRow({ field, value, error, onChange, onValidityChange }: RowProps) {
  const id = useId();
  const errorId = `${id}-error`;
  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id} title={field.description}>
        {field.title}
      </Label>
      <FieldControl
        id={id}
        field={field}
        value={value}
        onChange={onChange}
        describedBy={error === undefined ? undefined : errorId}
        onValidityChange={onValidityChange}
      />
      {error !== undefined && (
        <p id={errorId} className="text-xs text-fault">
          {error}
        </p>
      )}
    </div>
  );
}

interface SchemaFormProps {
  schema: JsonSchema;
  value: Settings;
  onChange: (next: Settings) => void;
  errors: Record<string, string>;
  /** Called with false while any JSON field holds text that does not parse, true otherwise. */
  onValidityChange?: (valid: boolean) => void;
}

/** One labelled control per schema field; a cleared field is dropped so its default applies. */
export function SchemaForm({ schema, value, onChange, errors, onValidityChange }: SchemaFormProps) {
  const [invalidNames, setInvalidNames] = useState<ReadonlySet<string>>(new Set());
  const setValidity = (name: string, valid: boolean) => {
    const next = new Set(invalidNames);
    if (valid) {
      next.delete(name);
    } else {
      next.add(name);
    }
    setInvalidNames(next);
    onValidityChange?.(next.size === 0);
  };
  const set = (name: string, next: unknown) => {
    const entries = Object.entries({ ...value, [name]: next });
    onChange(Object.fromEntries(entries.filter(([key]) => key !== name || next !== undefined)));
  };
  return (
    <div className="flex flex-col gap-3">
      {fieldsOf(schema).map((field) => (
        <FieldRow
          key={field.name}
          field={field}
          value={value[field.name]}
          error={errors[field.name]}
          onChange={(next) => set(field.name, next)}
          onValidityChange={(valid) => setValidity(field.name, valid)}
        />
      ))}
    </div>
  );
}
