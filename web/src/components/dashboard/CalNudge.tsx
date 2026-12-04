import { Button } from "@/components/ui/button";

const STEPS = [-100, -10, 10, 100];

interface CalNudgeProps {
  /** Current offsets in hertz; null when the transponder has none set. */
  down: number | null;
  up: number | null;
  disabled?: boolean;
  onChange: (down: number, up: number) => void;
}

function stepLabel(step: number): string {
  return step < 0 ? `−${Math.abs(step)}` : `+${step}`;
}

function Side({
  label,
  value,
  disabled,
  onStep,
}: {
  label: string;
  value: number | null;
  disabled: boolean;
  onStep: (step: number) => void;
}) {
  return (
    <div className="flex items-center gap-1">
      <span className="label w-12">{label}</span>
      {STEPS.map((step) => (
        <Button
          key={step}
          size="xs"
          variant="outline"
          disabled={disabled}
          onClick={() => onStep(step)}
        >
          {stepLabel(step)}
        </Button>
      ))}
      <span className="num ml-1 text-xs text-muted">{value === null ? "—" : `${value} Hz`}</span>
    </div>
  );
}

export function CalNudge({ down, up, disabled = false, onChange }: CalNudgeProps) {
  return (
    <div className="flex flex-col gap-1">
      <Side
        label="CAL DN"
        value={down}
        disabled={disabled}
        onStep={(s) => onChange((down ?? 0) + s, up ?? 0)}
      />
      <Side
        label="CAL UP"
        value={up}
        disabled={disabled}
        onStep={(s) => onChange(down ?? 0, (up ?? 0) + s)}
      />
    </div>
  );
}
