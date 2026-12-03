/** Backend origin, e.g. https://api.example.com. Set NEXT_PUBLIC_CSL_API_URL in .env.local. */
export const API_URL = (process.env.NEXT_PUBLIC_CSL_API_URL ?? "http://localhost:8000").replace(/\/+$/, "");

/** A request the server answered with an error. `message` is the server's `detail`. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export async function readJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`;
    throw new ApiError(detail, response.status);
  }
  return (await response.json()) as T;
}
