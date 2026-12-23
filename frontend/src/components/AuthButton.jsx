import { useEffect, useRef, useState } from 'react'
import {
  GOOGLE_CLIENT_ID, announceAuthChange, currentUser, loadGoogle, saveToken, signOut,
} from '../lib/googleAuth'
import { claimGuestWorkspace } from '../lib/api'
import { getUserId } from '../lib/userId'

const CLAIMED_KEY = 'metacatalog_claimed_by'

// After the first sign-in on this browser, move the guest workspace into the account once.
async function claimOnce(accountId) {
  if (localStorage.getItem(CLAIMED_KEY) === accountId) return
  try {
    await claimGuestWorkspace(getUserId())
    localStorage.setItem(CLAIMED_KEY, accountId)
  } catch (e) {
    console.warn('Could not move guest catalogs into the account:', e.message)
  }
}

export default function AuthButton() {
  const [user, setUser] = useState(() => currentUser())
  const [error, setError] = useState(null)
  const buttonRef = useRef(null)

  // Google tokens last about an hour; drop back to guest mode when this one runs out.
  useEffect(() => {
    if (!user) return
    const ms = user.exp * 1000 - Date.now() - 30_000
    const t = setTimeout(() => { setUser(currentUser()); announceAuthChange() }, Math.max(ms, 0))
    return () => clearTimeout(t)
  }, [user])

  useEffect(() => {
    if (!GOOGLE_CLIENT_ID || user) return
    let cancelled = false
    loadGoogle().then((google) => {
      if (cancelled || !google || !buttonRef.current) return
      google.accounts.id.initialize({
        client_id: GOOGLE_CLIENT_ID,
        callback: async ({ credential }) => {
          saveToken(credential)
          const u = currentUser()
          setUser(u)
          if (u) await claimOnce(u.id)
          announceAuthChange()
        },
      })
      google.accounts.id.renderButton(buttonRef.current, {
        type: 'standard', theme: 'outline', size: 'medium', text: 'signin', shape: 'pill',
      })
    }).catch((e) => !cancelled && setError(e.message))
    return () => { cancelled = true }
  }, [user])

  if (!GOOGLE_CLIENT_ID) return <div className="w-9" />
  if (error) return <span className="text-xs text-surface-400" title={error}>Sign-in unavailable</span>

  if (!user) {
    return <div id="btn-sign-in" ref={buttonRef}
      title="Optional: keeps your catalogs across browsers. Guests keep working without it." />
  }
  return (
    <div className="flex items-center gap-2">
      <span className="hidden md:inline text-xs text-surface-500 max-w-40 truncate" title={user.email}>
        {user.email}
      </span>
      <button id="btn-sign-out" onClick={() => { signOut(); setUser(null); announceAuthChange() }}
        className="px-3 py-2 rounded-lg text-sm text-surface-600 hover:bg-surface-50">
        Sign out
      </button>
    </div>
  )
}
