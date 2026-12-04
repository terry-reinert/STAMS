import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

interface ChoiceProps {
  label: string;
  /** Id of the trigger, for a `Label` whose `htmlFor` points at it. */
  id?: string;
  value: string | null;
  options: readonly string[];
  /** Display text for options whose value is not meant to be read, such as an id. */
  labels?: Record<string, string>;
  onChange: (value: string) => void;
  placeholder?: string;
  describedBy?: string | undefined;
  disabled?: boolean;
}

/** A labelled select over plain string options. */
export function Choice({
  label,
  id,
  value,
  options,
  labels = {},
  onChange,
  placeholder,
  describedBy,
  disabled = false,
}: ChoiceProps) {
  const items = options.map((option) => ({ value: option, label: labels[option] ?? option }));
  return (
    <Select
      value={value}
      items={items}
      disabled={disabled}
      onValueChange={(next) => next !== null && onChange(next)}
    >
      <SelectTrigger id={id} aria-label={label} aria-describedby={describedBy} className="w-full">
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        {options.map((option) => (
          <SelectItem key={option} value={option}>
            {labels[option] ?? option}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
