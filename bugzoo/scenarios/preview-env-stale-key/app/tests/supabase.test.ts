import { expect, it } from "vitest";
import { fetchProfiles, getSupabaseConfig } from "../src/lib/supabase";

it("reads the documented variables", () => {
  expect(getSupabaseConfig({ NEXT_PUBLIC_SUPABASE_URL: "https://x.supabase.co", NEXT_PUBLIC_SUPABASE_ANON_KEY: "k" })).toEqual(
    { url: "https://x.supabase.co", anonKey: "k" },
  );
});

it("surfaces Supabase errors with their message", async () => {
  const fetchImpl = (async () =>
    new Response(JSON.stringify({ message: "Invalid API key" }), { status: 401 })) as typeof fetch;
  await expect(fetchProfiles({ url: "https://x.supabase.co", anonKey: "old" }, fetchImpl)).rejects.toThrow(
    "Supabase request failed (401): Invalid API key",
  );
});
