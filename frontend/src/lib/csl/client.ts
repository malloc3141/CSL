import { sessionSocketUrl } from "./api";
import type { ClientCommand, ClientUsageEvent, ErrorEvent, LogEvent, ServerEvent, SessionSnapshot } from "./protocol";
import { applyEvent } from "./reducer";

export type ConnectionState = "idle" | "connecting" | "open" | "reconnecting" | "closed";

export interface SessionClientState {
  /** null until the first snapshot arrives. */
  snapshot: SessionSnapshot | null;
  connection: ConnectionState;
  /** Whether this socket has requested a typing hold. */
  typingHeld: boolean;
  /** Last error event from the server; cleared when the session moves on. */
  error: ErrorEvent | null;
}

export const IDLE_STATE: SessionClientState = { snapshot: null, connection: "idle", typingHeld: false, error: null };

// Usage-log events waiting for the socket (backend/docs/USAGE_LOG.md). Kept in sessionStorage so that they
// survive a reload and the step from / to /chat; capped so that a long outage cannot fill it.
const OUTBOX_KEY = "csl.usageOutbox.";
const OUTBOX_MAX = 200;

function readOutbox(sessionId: string): LogEvent[] {
  try {
    const parsed: unknown = JSON.parse(sessionStorage.getItem(OUTBOX_KEY + sessionId) ?? "[]");
    return Array.isArray(parsed) ? (parsed as LogEvent[]) : [];
  } catch {
    return [];
  }
}

function writeOutbox(sessionId: string, events: LogEvent[]): void {
  try {
    if (events.length) sessionStorage.setItem(OUTBOX_KEY + sessionId, JSON.stringify(events.slice(-OUTBOX_MAX)));
    else sessionStorage.removeItem(OUTBOX_KEY + sessionId);
  } catch {
    // storage unavailable: queued events are lost, the session goes on
  }
}

const CLEARS_ERROR = new Set<ServerEvent["type"]>([
  "session.snapshot",
  "turn.started",
  "message.completed",
  "classroom.ready",
  "phase.changed",
]);

/**
 * One WebSocket to one session. Reconnects with backoff; after every
 * (re)connect the server sends a full snapshot, so no events are missed.
 * Framework-free: subscribe() / getState() fit React's useSyncExternalStore.
 */
export class SessionClient {
  private state: SessionClientState = { ...IDLE_STATE };
  private listeners = new Set<() => void>();
  private socket: WebSocket | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private attempt = 0;
  private stopped = true;
  /** When an open socket dropped (ms), for the socket_reconnect log event. */
  private droppedAt: number | null = null;

  constructor(readonly sessionId: string) {}

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getState = (): SessionClientState => this.state;

  connect(): void {
    if (!this.stopped) return;
    this.stopped = false;
    this.attempt = 0;
    this.update({ connection: "connecting" });
    this.open();
  }

  close(): void {
    this.stopped = true;
    this.droppedAt = null; // leaving on purpose: the next connect() is not a reconnect
    clearTimeout(this.timer);
    const socket = this.socket;
    this.socket = null;
    socket?.close();
    this.update({ connection: "closed", typingHeld: false });
  }

  /** Returns false if the socket is not open (the command is dropped). */
  send(command: ClientCommand): boolean {
    if (this.socket?.readyState !== WebSocket.OPEN) return false;
    if (command.type === "typing.changed" && command.data.active === this.state.typingHeld) return true;
    this.socket.send(JSON.stringify(command));
    if (command.type === "typing.changed") {
      this.update({ typingHeld: command.data.active });
    } else if (command.type === "user.message" && command.data.text.trim() && this.state.typingHeld) {
      this.update({ typingHeld: false });
    }
    return true;
  }

  /**
   * Record a usage-log event (backend/docs/USAGE_LOG.md). Sent now if the socket is open, otherwise queued
   * and sent after the next (re)connect. Never throws and never waits: logging must not affect the session.
   */
  log(eventType: ClientUsageEvent, payload: Record<string, unknown> = {}): void {
    try {
      const messages = this.state.snapshot?.messages;
      const event: LogEvent = {
        eventType,
        payload,
        clientTs: Date.now() / 1000,
        turnIndex: messages ? messages.filter((message) => message.channel === "discussion").length : null,
      };
      if (!this.sendLog(event)) writeOutbox(this.sessionId, [...readOutbox(this.sessionId), event]);
    } catch {
      // never let logging break the page
    }
  }

  private sendLog(event: LogEvent): boolean {
    if (this.socket?.readyState !== WebSocket.OPEN) return false;
    try {
      // "type" first: the server recognizes log frames by their start (LOG_FRAME_PREFIX in app/main.py).
      this.socket.send(JSON.stringify({ type: "log.event", data: event }));
      return true;
    } catch {
      return false;
    }
  }

  private flushOutbox(): void {
    const queued = readOutbox(this.sessionId);
    if (!queued.length) return;
    const unsent = queued.filter((event) => !this.sendLog(event));
    writeOutbox(this.sessionId, unsent);
  }

  clearError(): void {
    if (this.state.error) this.update({ error: null });
  }

  private update(patch: Partial<SessionClientState>): void {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((listener) => listener());
  }

  private open(): void {
    const socket = new WebSocket(sessionSocketUrl(this.sessionId));
    this.socket = socket;
    let opened = false;
    socket.onopen = () => {
      opened = true;
      const attempts = this.attempt;
      this.attempt = 0;
      this.update({ connection: "open" });
      this.flushOutbox();
      if (this.droppedAt !== null) {
        this.log("socket_reconnect", { attempts, offline_s: (Date.now() - this.droppedAt) / 1000 });
        this.droppedAt = null;
      }
    };
    socket.onmessage = (message) => {
      this.receive(JSON.parse(message.data as string) as ServerEvent);
    };
    socket.onclose = (event) => {
      if (this.socket !== socket) return;
      this.socket = null;
      if (this.stopped) return;
      if (event.code === 4403 || event.code === 4404) {
        // origin not allowed / no such session: retrying will not help
        this.stopped = true;
        this.update({ connection: "closed", typingHeld: false });
        return;
      }
      this.attempt += 1;
      if (opened) this.droppedAt ??= Date.now(); // a first connection that failed did not drop
      this.update({ connection: "reconnecting", typingHeld: false });
      this.timer = setTimeout(() => this.open(), Math.min(500 * 2 ** this.attempt, 8000));
    };
  }

  private receive(event: ServerEvent): void {
    if (event.type === "pong") return;
    if (event.type === "error") {
      this.update({ error: event.data });
      return;
    }
    const snapshot = applyEvent(this.state.snapshot, event);
    const error = CLEARS_ERROR.has(event.type) ? null : this.state.error;
    if (snapshot !== this.state.snapshot || error !== this.state.error) this.update({ snapshot, error });
  }
}
