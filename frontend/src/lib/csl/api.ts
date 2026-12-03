import { API_URL, readJson } from "./http";
export { API_URL, ApiError } from "./http";
import type {
  CreateSessionRequest,
  CreateSessionResponse,
  Health,
  SessionSnapshot,
  SessionSummary,
  User,
} from "./protocol";

export function sessionSocketUrl(sessionId: string): string {
  return `${API_URL.replace(/^http/, "ws")}/ws/sessions/${sessionId}`;
}

/**
 * Create a session. Pass the current user ID to record ownership;
 * pass `userId: null` to create one without a user.
 */
export async function createSession(request: CreateSessionRequest): Promise<CreateSessionResponse> {
  const response = await fetch(`${API_URL}/api/sessions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
  });
  return readJson<CreateSessionResponse>(response);
}

/** The server's default pipeline and the pipelines a session can ask for by name. */
export async function fetchHealth(): Promise<Health> {
  return readJson<Health>(await fetch(`${API_URL}/api/health`, { cache: "no-store" }));
}

export async function fetchSession(sessionId: string): Promise<SessionSnapshot> {
  return readJson<SessionSnapshot>(await fetch(`${API_URL}/api/sessions/${sessionId}`));
}

/** Every session the user created while signed in, newest first. */
export async function fetchUserSessions(userId: User["userId"]): Promise<SessionSummary[]> {
  const response = await fetch(`${API_URL}/api/users/${encodeURIComponent(userId)}/sessions`, { cache: "no-store" });
  return readJson<SessionSummary[]>(response);
}
