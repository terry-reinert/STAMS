import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

interface ChoiceProps {
  label: string;
  value: string | null;
  options: readonly string[];
  onChange: (value: string) => void;
  placeholder?: string;
  describedBy?: string | undefined;
  disabled?: boolean;
}

/** A labelled select over plain string options. */
export function Choice({
  label,
  value,
  options,
  onChange,
  placeholder,
  describedBy,
  disabled = false,
}: ChoiceProps) {
  const items = options.map((option) => ({ value: option, label: option }));
  return (
    <Select
      value={value}
      items={items}
      disabled={disabled}
      onValueChange={(next) => next !== null && onChange(next)}
    >
      <SelectTrigger aria-label={label} aria-describedby={describedBy} className="w-full">
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        {options.map((option) => (
          <SelectItem key={option} value={option}>
            {option}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
