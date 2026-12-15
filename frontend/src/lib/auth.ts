// ZigOS sign-in, the same flow as ARM: ZigOS login page → /auth/callback?code= → exchange for tokens.
const SESSION_KEY = 'zigos-cost-session'
export const apiBase = import.meta.env.DEV ? '/api' : ''

type Session = { access_token: string; refresh_token: string | null }
type AuthConfig = { mode: 'zigos' | 'local' | 'off'; login_url: string | null }

let config: AuthConfig | null = null
let refreshing: Promise<boolean> | null = null
const handledCodes = new Set<string>()

const readSession = (): Session | null => {
  try { return JSON.parse(localStorage.getItem(SESSION_KEY) ?? 'null') } catch { return null }
}
const saveSession = (session: Session) => localStorage.setItem(SESSION_KEY, JSON.stringify(session))

export const authHeader = (): Record<string, string> => {
  const session = readSession()
  return session ? { Authorization: `Bearer ${session.access_token}` } : {}
}

async function post(path: string, body: unknown) {
  const response = await fetch(apiBase + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  const payload = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : 'Sign-in failed. Try again.')
  return payload
}

export function signIn() {
  if (config?.login_url) window.location.assign(config.login_url)
}

export function signOut() {
  localStorage.removeItem(SESSION_KEY)
  if (config?.mode === 'zigos') signIn()
  else window.location.reload()
}

/** Finish a ZigOS redirect if there is one, then make sure we have a session. Returns false while redirecting. */
export async function startAuth(): Promise<boolean> {
  config = await fetch(`${apiBase}/auth/config`).then(response => response.json())
  const code = new URLSearchParams(window.location.search).get('code')?.trim()
  if (window.location.pathname === '/auth/callback') {
    if (code && !handledCodes.has(code)) {
      handledCodes.add(code)
      saveSession(await post('/auth/zigos/exchange-code', { code }))
    }
    window.history.replaceState(null, '', '/#overview')
  }
  if (config?.mode === 'zigos' && !readSession()) {
    signIn()
    return false
  }
  return true
}

/** After a 401: try the refresh token once; if that fails, start a new sign-in. */
export async function recoverSession(): Promise<boolean> {
  const session = readSession()
  if (config?.mode !== 'zigos') return false
  if (session?.refresh_token) {
    refreshing ??= post('/auth/refresh', { refresh_token: session.refresh_token })
      .then(next => { saveSession(next); return true })
      .catch(() => false)
      .finally(() => { refreshing = null })
    if (await refreshing) return true
  }
  localStorage.removeItem(SESSION_KEY)
  signIn()
  return false
}
