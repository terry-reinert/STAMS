// oxlint-disable unicorn/prefer-add-event-listener -- one owner per socket; stop() detaches by nulling
import type { StationEvent } from "@/api/types";

export type ConnectionStatus = "connected" | "disconnected";

export interface ConnectOptions {
  url: string;
  onEvent: (event: StationEvent) => void;
  onStatus: (status: ConnectionStatus) => void;
  WebSocketImpl?: typeof WebSocket;
  minBackoffMs?: number;
  maxBackoffMs?: number;
  pingMs?: number;
}

export function eventsUrl(location: { protocol: string; host: string }): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/api/v1/events`;
}

function parseEvent(data: unknown): StationEvent | null {
  if (typeof data !== "string") {
    return null;
  }
  try {
    const parsed: unknown = JSON.parse(data);
    const type = (parsed as { type?: unknown } | null)?.type;
    return typeof type === "string" ? (parsed as StationEvent) : null;
  } catch {
    return null;
  }
}

export function connectEvents(options: ConnectOptions): () => void {
  const {
    url,
    onEvent,
    onStatus,
    WebSocketImpl = WebSocket,
    minBackoffMs = 1000,
    maxBackoffMs = 30000,
    pingMs = 20000,
  } = options;
  let backoff = minBackoffMs;
  let socket: WebSocket | null = null;
  let pingTimer: ReturnType<typeof setInterval> | undefined;
  let retryTimer: ReturnType<typeof setTimeout> | undefined;
  let silenceTimer: ReturnType<typeof setTimeout> | undefined;

  const dropped = (): void => {
    clearInterval(pingTimer);
    clearTimeout(silenceTimer);
    onStatus("disconnected");
    retryTimer = setTimeout(open, backoff);
    backoff = Math.min(backoff * 2, maxBackoffMs);
  };

  const watchSilence = (current: WebSocket): void => {
    clearTimeout(silenceTimer);
    silenceTimer = setTimeout(() => {
      current.onclose = null;
      current.onerror = null;
      current.close();
      dropped();
    }, 2 * pingMs);
  };

  function open(): void {
    const current = new WebSocketImpl(url);
    socket = current;
    current.onopen = () => {
      backoff = minBackoffMs;
      onStatus("connected");
      watchSilence(current);
      pingTimer = setInterval(() => current.send(JSON.stringify({ type: "ping" })), pingMs);
    };
    current.onmessage = (message) => {
      watchSilence(current);
      const event = parseEvent(message.data);
      if (event !== null) {
        onEvent(event);
      }
    };
    current.onerror = () => onStatus("disconnected");
    current.onclose = dropped;
  }

  open();

  return () => {
    clearInterval(pingTimer);
    clearTimeout(retryTimer);
    clearTimeout(silenceTimer);
    if (socket !== null) {
      socket.onclose = null;
      socket.onerror = null;
      socket.close();
    }
  };
}
