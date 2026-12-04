import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { connectEvents, eventsUrl } from "@/lib/ws";

class FakeSocket {
  static instances: FakeSocket[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((message: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  sent: string[] = [];
  closed = false;

  constructor(readonly url: string) {
    FakeSocket.instances.push(this);
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {
    this.closed = true;
  }
}

const Impl = FakeSocket as unknown as typeof WebSocket;

function latest(): FakeSocket {
  const socket = FakeSocket.instances.at(-1);
  if (socket === undefined) {
    throw new Error("no socket was created");
  }
  return socket;
}

function connect() {
  const onEvent = vi.fn();
  const onStatus = vi.fn();
  const stop = connectEvents({
    url: "ws://h/api/v1/events",
    onEvent,
    onStatus,
    WebSocketImpl: Impl,
  });
  return { onEvent, onStatus, stop };
}

beforeEach(() => {
  FakeSocket.instances = [];
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("connectEvents", () => {
  it("opens the url and reports connected", () => {
    const { onStatus } = connect();
    expect(latest().url).toBe("ws://h/api/v1/events");
    latest().onopen?.();
    expect(onStatus).toHaveBeenLastCalledWith("connected");
  });

  it("dispatches parsed messages", () => {
    const { onEvent } = connect();
    const event = { type: "track.alert", time: "t", data: { reason: "x" } };
    latest().onmessage?.({ data: JSON.stringify(event) });
    expect(onEvent).toHaveBeenCalledWith(event);
  });

  it("drops malformed frames without throwing", () => {
    const { onEvent } = connect();
    expect(() => latest().onmessage?.({ data: "{not json" })).not.toThrow();
    latest().onmessage?.({ data: JSON.stringify({ no: "type" }) });
    latest().onmessage?.({ data: "null" });
    latest().onmessage?.({ data: new ArrayBuffer(1) });
    expect(onEvent).not.toHaveBeenCalled();
  });

  it("leaves the status to the close handler when an error arrives", () => {
    const { onStatus } = connect();
    latest().onopen?.();
    latest().onerror?.();
    expect(onStatus).toHaveBeenLastCalledWith("connected");
    expect(onStatus).toHaveBeenCalledTimes(1);
  });

  it("sends a ping every interval once open", () => {
    connect();
    latest().onopen?.();
    vi.advanceTimersByTime(19999);
    expect(latest().sent).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(latest().sent).toEqual(['{"type":"ping"}']);
    latest().onmessage?.({ data: JSON.stringify({ type: "pong", time: "t" }) });
    vi.advanceTimersByTime(20000);
    expect(latest().sent).toHaveLength(2);
  });

  it("stops pinging after the socket closes", () => {
    connect();
    const first = latest();
    first.onopen?.();
    first.onclose?.();
    vi.advanceTimersByTime(60000);
    expect(first.sent).toEqual([]);
  });

  it("stops reconnecting and closes the socket when the returned function runs", () => {
    const { stop, onStatus } = connect();
    const socket = latest();
    socket.onopen?.();
    stop();
    expect(socket.closed).toBe(true);
    expect(socket.onclose).toBeNull();
    onStatus.mockClear();
    vi.advanceTimersByTime(120000);
    expect(FakeSocket.instances).toHaveLength(1);
    expect(socket.sent).toEqual([]);
    expect(onStatus).not.toHaveBeenCalled();
  });

  it("cancels a pending reconnect when stopped", () => {
    const { stop } = connect();
    latest().onclose?.();
    stop();
    vi.advanceTimersByTime(60000);
    expect(FakeSocket.instances).toHaveLength(1);
  });
});

describe("reconnect backoff", () => {
  it("reconnects with doubling backoff capped at the maximum", () => {
    const { onStatus } = connect();
    latest().onclose?.();
    expect(onStatus).toHaveBeenLastCalledWith("disconnected");
    vi.advanceTimersByTime(999);
    expect(FakeSocket.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeSocket.instances).toHaveLength(2);

    latest().onclose?.();
    vi.advanceTimersByTime(1999);
    expect(FakeSocket.instances).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(FakeSocket.instances).toHaveLength(3);

    for (let i = 0; i < 8; i += 1) {
      latest().onclose?.();
      vi.advanceTimersByTime(30000);
    }
    const count = FakeSocket.instances.length;
    latest().onclose?.();
    vi.advanceTimersByTime(29999);
    expect(FakeSocket.instances).toHaveLength(count);
    vi.advanceTimersByTime(1);
    expect(FakeSocket.instances).toHaveLength(count + 1);
  });

  it("resets the backoff after a successful open", () => {
    connect();
    latest().onclose?.();
    vi.advanceTimersByTime(1000);
    latest().onclose?.();
    vi.advanceTimersByTime(2000);
    latest().onopen?.();
    latest().onclose?.();
    vi.advanceTimersByTime(1000);
    expect(FakeSocket.instances).toHaveLength(4);
  });
});

describe("liveness watchdog", () => {
  it("closes a socket that stays silent for two ping intervals and reconnects", () => {
    const { onStatus } = connect();
    const silent = latest();
    silent.onopen?.();
    onStatus.mockClear();
    vi.advanceTimersByTime(39999);
    expect(silent.closed).toBe(false);
    vi.advanceTimersByTime(1);
    expect(silent.closed).toBe(true);
    expect(onStatus).toHaveBeenCalledTimes(1);
    expect(onStatus).toHaveBeenLastCalledWith("disconnected");
    vi.advanceTimersByTime(1000);
    expect(FakeSocket.instances).toHaveLength(2);
    vi.advanceTimersByTime(60000);
    expect(silent.sent).toEqual(['{"type":"ping"}']);
  });

  it("closes and retries a socket that never opens", () => {
    const { onStatus } = connect();
    const stuck = latest();
    vi.advanceTimersByTime(39999);
    expect(stuck.closed).toBe(false);
    vi.advanceTimersByTime(1);
    expect(stuck.closed).toBe(true);
    expect(stuck.onclose).toBeNull();
    expect(onStatus).toHaveBeenCalledTimes(1);
    expect(onStatus).toHaveBeenLastCalledWith("disconnected");
    vi.advanceTimersByTime(1000);
    expect(FakeSocket.instances).toHaveLength(2);
  });

  it("keeps a socket open while messages keep arriving", () => {
    connect();
    const live = latest();
    live.onopen?.();
    for (let i = 0; i < 10; i += 1) {
      vi.advanceTimersByTime(30000);
      live.onmessage?.({ data: JSON.stringify({ type: "pong", time: "t" }) });
    }
    expect(live.closed).toBe(false);
    expect(FakeSocket.instances).toHaveLength(1);
  });

  it("counts an unparseable frame as proof of life", () => {
    connect();
    const live = latest();
    live.onopen?.();
    vi.advanceTimersByTime(30000);
    live.onmessage?.({ data: "{not json" });
    vi.advanceTimersByTime(30000);
    expect(live.closed).toBe(false);
  });
});

describe("eventsUrl", () => {
  it.each([
    [{ protocol: "http:", host: "localhost:8730" }, "ws://localhost:8730/api/v1/events"],
    [{ protocol: "https:", host: "stams.example" }, "wss://stams.example/api/v1/events"],
  ])("builds %j", (location, expected) => {
    expect(eventsUrl(location)).toBe(expected);
  });
});
