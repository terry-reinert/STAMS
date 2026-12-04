import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function FieldError({ id, message }: { id: string; message: string | undefined }) {
  return message === undefined ? null : (
    <p id={id} className="text-xs text-fault">
      {message}
    </p>
  );
}

interface TextFieldProps {
  id: string;
  label: string;
  value: string;
  error: string | undefined;
  onChange: (value: string) => void;
  numeric?: boolean;
  /** Extra text announced with the field, such as a note under it. */
  note?: string;
}

/** A labelled input whose error, and optional note, are announced as its description. */
export function TextField({
  id,
  label,
  value,
  error,
  onChange,
  numeric = false,
  note,
}: TextFieldProps) {
  const described = [
    note === undefined ? undefined : `${id}-note`,
    error === undefined ? undefined : `${id}-error`,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type={numeric ? "number" : "text"}
        step={numeric ? "any" : undefined}
        value={value}
        aria-describedby={described === "" ? undefined : described}
        onChange={(event) => onChange(event.target.value)}
      />
      {note !== undefined && (
        <p id={`${id}-note`} className="text-xs text-muted">
          {note}
        </p>
      )}
      <FieldError id={`${id}-error`} message={error} />
    </div>
  );
}
