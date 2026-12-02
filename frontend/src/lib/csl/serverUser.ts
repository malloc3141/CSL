import { cache } from "react";
import { cookies } from "next/headers";
import { API_URL, readJson } from "./http";
import type { SessionSummary, User } from "./protocol";

export const USER_COOKIE = "csl.userId";

async function userRequest(userId: string, suffix = "") {
  return fetch(`${API_URL}/api/users/${encodeURIComponent(userId)}${suffix}`, { cache: "no-store" });
}

export const getCurrentUserId = cache(async () => (await cookies()).get(USER_COOKIE)?.value);

export const getCurrentUser = cache(async () => {
  const userId = await getCurrentUserId();
  if (!userId) return null;

  const response = await userRequest(userId);
  return response.status === 404 ? null : readJson<User>(response);
});

export async function getUserSessions(userId: string) {
  return readJson<SessionSummary[]>(await userRequest(userId, "/sessions"));
}
