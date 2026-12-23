import { useEffect, useState } from 'react'
import { supabase } from '../lib/supabase'
import { claimGuestWorkspace } from '../lib/api'
import { getUserId } from '../lib/userId'

const CLAIMED_KEY = 'metacatalog_claimed_by'

// After the first sign-in on this browser, move the guest workspace into the account once.
async function claimOnce(userId) {
  if (localStorage.getItem(CLAIMED_KEY) === userId) return
  try {
    await claimGuestWorkspace(getUserId())
    localStorage.setItem(CLAIMED_KEY, userId)
  } catch (e) {
    console.warn('Could not move guest catalogs into the account:', e.message)
  }
}

export default function AuthButton() {
  const [session, setSession] = useState(null)

  useEffect(() => {
    if (!supabase) return
    supabase.auth.getSession().then(({ data }) => setSession(data.session))
    const { data } = supabase.auth.onAuthStateChange((event, s) => {
      setSession(s)
      // Pages reload their data once the identity (and any claimed catalogs) are in place.
      const announce = () => window.dispatchEvent(new CustomEvent('auth-changed', { detail: { signedIn: !!s } }))
      if (event === 'SIGNED_IN' && s) claimOnce(s.user.id).then(announce)
      else if (event === 'SIGNED_OUT') announce()
    })
    return () => data.subscription.unsubscribe()
  }, [])

  if (!supabase) return <div className="w-9" />

  if (!session) {
    return (
      <button id="btn-sign-in"
        onClick={() => supabase.auth.signInWithOAuth({
          provider: 'google', options: { redirectTo: `${window.location.origin}/history` },
        })}
        title="Optional: keeps your catalogs across browsers. Guests keep working without it."
        className="px-4 py-2 rounded-lg text-sm font-medium border border-surface-200 text-surface-700 hover:bg-surface-50">
        Sign in
      </button>
    )
  }
  return (
    <div className="flex items-center gap-2">
      <span className="hidden md:inline text-xs text-surface-500 max-w-40 truncate" title={session.user.email}>
        {session.user.email}
      </span>
      <button id="btn-sign-out" onClick={() => supabase.auth.signOut()}
        className="px-3 py-2 rounded-lg text-sm text-surface-600 hover:bg-surface-50">
        Sign out
      </button>
    </div>
  )
}
