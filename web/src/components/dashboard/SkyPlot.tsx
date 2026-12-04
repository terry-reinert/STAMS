import type { Look } from "@/api/types";
import { polarToXy } from "@/lib/sky";

interface SkyPlotProps {
  path: Look[];
  marker?: { az: number; el: number } | null;
  size?: number;
}

const RADIUS = 100;
const LABEL_RADIUS = 111;
const RINGS = [0, 30, 60];
const COMPASS = [
  { letter: "N", az: 0 },
  { letter: "E", az: 90 },
  { letter: "S", az: 180 },
  { letter: "W", az: 270 },
];

function toPoint(look: Look): { x: number; y: number } {
  return polarToXy(look.azimuth_deg, look.elevation_deg, RADIUS);
}

function peakOf(path: Look[]): Look | null {
  return path.reduce<Look | null>(
    (best, look) => (best === null || look.elevation_deg > best.elevation_deg ? look : best),
    null,
  );
}

function Compass() {
  return (
    <>
      {RINGS.map((el) => (
        <circle
          key={el}
          r={((90 - el) / 90) * RADIUS}
          fill="none"
          stroke="var(--stams-border)"
          strokeWidth={1}
        />
      ))}
      {COMPASS.map(({ letter, az }) => {
        const { x, y } = polarToXy(az, 0, LABEL_RADIUS);
        return (
          <text
            key={letter}
            x={x}
            y={y}
            textAnchor="middle"
            dominantBaseline="central"
            fontSize={9}
            fill="var(--stams-muted)"
          >
            {letter}
          </text>
        );
      })}
    </>
  );
}

function Marker({ az, el }: { az: number; el: number }) {
  const { x, y } = polarToXy(az, el, RADIUS);
  return (
    <g data-testid="sky-marker">
      <circle cx={x} cy={y} r={9} fill="var(--stams-accent)" opacity={0.25} />
      <circle cx={x} cy={y} r={4} fill="var(--stams-accent)" />
    </g>
  );
}

function PassMarks({ path }: { path: Look[] }) {
  const first = path[0];
  const peak = peakOf(path);
  const aosAt = first === undefined ? null : toPoint(first);
  const peakAt = peak === null ? null : toPoint(peak);
  const points = path.map((look) => {
    const { x, y } = toPoint(look);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  return (
    <>
      {path.length > 1 && (
        <polyline
          points={points.join(" ")}
          fill="none"
          stroke="var(--stams-fg)"
          strokeWidth={1.5}
        />
      )}
      {aosAt !== null && (
        <circle
          data-testid="sky-aos"
          cx={aosAt.x}
          cy={aosAt.y}
          r={4}
          fill="var(--stams-panel)"
          stroke="var(--stams-fg)"
          strokeWidth={1.5}
        />
      )}
      {peakAt !== null && (
        <circle data-testid="sky-peak" cx={peakAt.x} cy={peakAt.y} r={3.5} fill="var(--stams-fg)" />
      )}
    </>
  );
}

export function SkyPlot({ path, marker = null, size = 240 }: SkyPlotProps) {
  return (
    <svg
      viewBox="-125 -125 250 250"
      width={size}
      height={size}
      role="img"
      aria-label="Sky plot of the pass"
    >
      <Compass />
      <PassMarks path={path} />
      {marker !== null && <Marker az={marker.az} el={marker.el} />}
    </svg>
  );
}
