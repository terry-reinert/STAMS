import type { StationEvent } from "@/api/types";

/** Identity of an event: the server's recent list and the live stream repeat the same one. */
export function eventKey(event: StationEvent): string {
  return `${event.time}${event.type}${JSON.stringify(event.data)}`;
}

/** Union of the server's recent events and the live ones, newest first. */
export function mergeEvents(recent: StationEvent[], live: StationEvent[]): StationEvent[] {
  const unique = new Map<string, StationEvent>();
  for (const event of [...recent, ...live]) {
    if (!unique.has(eventKey(event))) {
      unique.set(eventKey(event), event);
    }
  }
  return [...unique.values()].toSorted((a, b) => Date.parse(b.time) - Date.parse(a.time));
}
