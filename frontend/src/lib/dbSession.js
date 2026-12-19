// The live database connection for this tab, kept only in memory.
// Not in localStorage, sessionStorage or router state, so it never touches disk
// or browser history; a reload forgets it and the user re-enters it.
let current = null

export function rememberConnection(dsn, schema) {
  current = { dsn, schema: schema || 'public' }
}

export function getConnection() {
  return current
}

export function forgetConnection() {
  current = null
}
