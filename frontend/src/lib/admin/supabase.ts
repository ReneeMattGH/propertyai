import { createClient, type SupabaseClient } from "@supabase/supabase-js";

/**
 * Founder sign-in for the admin dashboard. It uses the website's public
 * Supabase values (the URL and the publishable key, both meant for browsers);
 * the start script copies them from the website's .env.local. The founder role
 * itself is checked by the website on every admin call, never here.
 */
const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
const publishableKey =
  process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY || process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;

export const isAdminAuthConfigured = Boolean(
  url && publishableKey && url !== "https://placeholder.supabase.co" && publishableKey !== "placeholder_anon_key",
);

let client: SupabaseClient | null = null;

export function getSupabaseClient(): SupabaseClient {
  if (!isAdminAuthConfigured || !url || !publishableKey) {
    throw new Error(
      "Admin sign-in is not configured. Start the backend with scripts\\start-creston.ps1, or set NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY for this app.",
    );
  }
  if (!client) {
    client = createClient(url, publishableKey, {
      auth: { persistSession: true, autoRefreshToken: true, storageKey: "crestion-admin-auth" },
    });
  }
  return client;
}
