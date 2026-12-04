const MINUS = "−";

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

export function formatMhz(hz: number): string {
  const digits = String(Math.round(hz)).padStart(7, "0");
  const khz = digits.slice(-6, -3);
  const units = digits.slice(-3);
  return `${digits.slice(0, -6)}.${khz}.${units}`;
}

export function formatHzOffset(hz: number): string {
  const rounded = Math.round(hz);
  if (rounded === 0) {
    return "0 Hz";
  }
  const sign = rounded < 0 ? MINUS : "+";
  const magnitude = Math.abs(rounded);
  if (magnitude < 1000) {
    return `${sign}${magnitude} Hz`;
  }
  const khz = (magnitude / 1000).toFixed(1).replace(/\.0$/, "");
  return `${sign}${khz} kHz`;
}

export function formatDeg(deg: number, decimals = 1): string {
  return `${deg.toFixed(decimals)}°`;
}

export function formatUtcTime(iso: string): string {
  return new Date(iso).toISOString().slice(11, 19);
}

const PREVIEW_BYTES = 32;

/** The first bytes of a frame in pairs, with an ellipsis when the frame is longer. */
export function formatHexPreview(hex: string): string {
  const pairs = hex.slice(0, PREVIEW_BYTES * 2).match(/.{1,2}/g) ?? [];
  return pairs.join(" ") + (hex.length > PREVIEW_BYTES * 2 ? " …" : "");
}

export function formatUtcDate(iso: string): string {
  return new Date(iso).toISOString().slice(0, 10);
}

export function formatCountdown(seconds: number): string {
  if (seconds < 0) {
    return "now";
  }
  const total = Math.floor(seconds);
  if (total < 60) {
    return `${total}s`;
  }
  if (total < 3600) {
    return `${Math.floor(total / 60)}m ${total % 60}s`;
  }
  return `${Math.floor(total / 3600)}h ${pad2(Math.floor((total % 3600) / 60))}m`;
}

export function formatDuration(seconds: number): string {
  const total = Math.floor(seconds);
  if (total < 60) {
    return `${total}s`;
  }
  if (total < 3600) {
    return `${Math.floor(total / 60)}m`;
  }
  return `${Math.floor(total / 3600)}h ${pad2(Math.floor((total % 3600) / 60))}m`;
}

export function formatAge(iso: string | null, now: Date): string {
  if (iso === null) {
    return "never";
  }
  const seconds = (now.getTime() - new Date(iso).getTime()) / 1000;
  if (seconds < 60) {
    return "just now";
  }
  if (seconds < 3600) {
    return `${Math.floor(seconds / 60)}m ago`;
  }
  if (seconds < 86400) {
    return `${Math.floor(seconds / 3600)}h ago`;
  }
  return `${Math.floor(seconds / 86400)}d ago`;
}

export function parseMhz(text: string): number | null {
  const cleaned = text.trim().replace(",", ".");
  if (!/^(\d+\.?\d*|\.\d+)$/.test(cleaned)) {
    return null;
  }
  return Math.round(Number.parseFloat(cleaned) * 1_000_000);
}
