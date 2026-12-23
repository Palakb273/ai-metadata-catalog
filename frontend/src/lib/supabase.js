import { createClient } from '@supabase/supabase-js'

// Optional: without these, the app runs in guest mode only.
// The anon key is designed to be public; it only lets the browser start a sign-in.
const url = import.meta.env.VITE_SUPABASE_URL
const anonKey = import.meta.env.VITE_SUPABASE_ANON_KEY

export const supabase = url && anonKey ? createClient(url, anonKey) : null

/** Current access token, or null for guests. supabase-js refreshes it before it expires. */
export async function accessToken() {
  if (!supabase) return null
  const { data } = await supabase.auth.getSession()
  return data.session?.access_token ?? null
}
