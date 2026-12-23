// "Sign in with Google" via Google Identity Services. Optional: without
// VITE_GOOGLE_CLIENT_ID the app runs in guest mode only.
//
// Google returns an ID token (a signed JWT, valid for about an hour). The backend
// verifies it on every request; nothing here is trusted by the server.

export const GOOGLE_CLIENT_ID = import.meta.env.VITE_GOOGLE_CLIENT_ID || ''
const TOKEN_KEY = 'metacatalog_google_token'
const SCRIPT = 'https://accounts.google.com/gsi/client'

let scriptPromise = null

export function loadGoogle() {
  if (!GOOGLE_CLIENT_ID) return Promise.resolve(null)
  if (!scriptPromise) {
    scriptPromise = new Promise((resolve, reject) => {
      const s = document.createElement('script')
      s.src = SCRIPT
      s.async = true
      s.onload = () => resolve(window.google)
      s.onerror = () => { scriptPromise = null; reject(new Error('Could not load Google sign-in')) }
      document.head.appendChild(s)
    })
  }
  return scriptPromise
}

/** Decode the token's payload for display (email, expiry). Not a security check. */
function claims(token) {
  try {
    const b64 = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')
    return JSON.parse(atob(b64))
  } catch {
    return null
  }
}

/** The signed-in user ({ id, email, exp }) or null; expired tokens are dropped. */
export function currentUser() {
  const token = localStorage.getItem(TOKEN_KEY)
  const c = token && claims(token)
  if (!c || c.exp * 1000 < Date.now() + 30_000) {
    if (token) localStorage.removeItem(TOKEN_KEY)
    return null
  }
  return { id: c.sub, email: c.email, exp: c.exp }
}

/** Token to send to the API, or null for guests. */
export function idToken() {
  return currentUser() ? localStorage.getItem(TOKEN_KEY) : null
}

export function saveToken(token) {
  localStorage.setItem(TOKEN_KEY, token)
}

export function signOut() {
  localStorage.removeItem(TOKEN_KEY)
  window.google?.accounts.id.disableAutoSelect()
}

export function announceAuthChange() {
  window.dispatchEvent(new CustomEvent('auth-changed', { detail: { signedIn: !!currentUser() } }))
}
