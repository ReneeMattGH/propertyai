import { getSupabaseClient } from "@/lib/admin/supabase";

/**
 * Calls the website's founder API (/api/ops/...) from the admin dashboard.
 *
 * Requests go to /portal-api on this app, which next.config.ts forwards to the
 * website server-side, so the browser never needs cross-origin access. The
 * founder's own Supabase token travels with every call and the website checks
 * the founder or staff role on each one, exactly as it did for /ops.
 */
export async function portalFetch(path: string, init: RequestInit = {}): Promise<Response> {
  if (!path.startsWith("/api/ops/")) throw new Error(`portalFetch only reaches the founder API (/api/ops/...), got ${path}`);
  const { data } = await getSupabaseClient().auth.getSession();
  const token = data.session?.access_token;
  if (!token) throw new Error("Your admin session has ended. Sign in again.");
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  return fetch(`/portal-api${path.slice("/api".length)}`, { ...init, headers, cache: "no-store" });
}

/** Address of the client website, for "view as the client" links. */
export const WEBSITE_URL = (process.env.NEXT_PUBLIC_WEBSITE_URL || "http://127.0.0.1:3100").replace(/\/$/, "");
