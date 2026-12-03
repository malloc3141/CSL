"use server";

import { cookies } from "next/headers";
import { API_URL, ApiError, readJson } from "./http";
import { USER_COOKIE } from "./serverUser";
import type { LoginResponse } from "./protocol";

export async function signIn(name: string) {
  let result: LoginResponse;
  try {
    result = await readJson<LoginResponse>(await fetch(`${API_URL}/api/users/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    }));
  } catch (cause) {
    // `status` is undefined when the server was not reached.
    return { error: cause instanceof Error ? cause.message : String(cause), status: cause instanceof ApiError ? cause.status : undefined };
  }

  (await cookies()).set(USER_COOKIE, result.user.userId, {
    httpOnly: true,
    sameSite: "lax",
    path: "/",
    maxAge: 60 * 60 * 24 * 365,
  });
  return { success: true };
}

export async function signOut() {
  (await cookies()).delete(USER_COOKIE);
}
