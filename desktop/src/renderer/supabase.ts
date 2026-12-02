import { createClient, type SupabaseClient } from "@supabase/supabase-js";

let client: SupabaseClient | null = null;
let key = "";

/** Publishable key only; the session is the signed-in staff member's. */
export function supabaseFor(url: string, publishableKey: string): SupabaseClient | null {
  if (!url || !publishableKey) return null;
  const next = `${url}|${publishableKey}`;
  if (!client || key !== next) {
    client = createClient(url, publishableKey, { auth: { persistSession: true, autoRefreshToken: true } });
    key = next;
  }
  return client;
}
