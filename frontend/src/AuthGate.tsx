import { useEffect, useState } from 'react'
import { ArrowRight } from 'lucide-react'
import App from './App'
import logo from './assets/zig-logo.png'
import { api, ApiError, jsonRequest, type Account } from './subscriptions'

const returnKey = 'zig-cost-return'
let callbackExchange: Promise<Account> | undefined
let bootstrap: ReturnType<typeof session> | undefined

async function session() {
  const mode = await api<{ data_mode: string; sign_in_required?: boolean }>('/api/auth/mode')
  if (mode.data_mode !== 'live') {
    throw new ApiError('Connect to the live Cost Management server to sign in.', 503)
  }
  const signInRequired = mode.sign_in_required !== false
  if (signInRequired && window.location.pathname === '/auth/callback') {
    if (!callbackExchange) {
      const params = new URLSearchParams(window.location.search)
      window.history.replaceState({}, '', '/')
      const code = params.get('code'), app = params.get('app'), state = params.get('state')
      if (!code || !app || !state) throw new Error('Start a new sign-in from this workspace.')
      callbackExchange = api<Account>('/api/auth/zigos/exchange-code', jsonRequest('POST', { code, app, state }))
    }
    const user = await callbackExchange
    const route = sessionStorage.getItem(returnKey)
    sessionStorage.removeItem(returnKey)
    if (route?.startsWith('#')) window.history.replaceState({}, '', route)
    return { account: user, signInRequired }
  }
  const account = await api<Account>('/api/auth/me')
  return { account, signInRequired }
}

export default function AuthGate() {
  const [user, setUser] = useState<Awaited<ReturnType<typeof session>> | null>(null)
  const [loading, setLoading] = useState(true)
  const [message, setMessage] = useState('')
  const [signInUnavailable, setSignInUnavailable] = useState(false)
  useEffect(() => {
    let mounted = true
    bootstrap ??= session()
    bootstrap.then(result => { if (mounted) setUser(result) }).catch(error => {
      if (!mounted) return
      if (error instanceof ApiError) {
        if (error.status === 401 && !callbackExchange) return
        setSignInUnavailable(error.status === 404 || error.status >= 500)
        setMessage(error.status === 404
          ? 'This server is missing the ZigOS sign-in routes. Restart Cost Management and try again.'
          : error.message)
      } else {
        setSignInUnavailable(error instanceof TypeError)
        setMessage(error instanceof TypeError ? 'Could not reach Cost Management. Try again when the server is available.' : (error as Error).message)
      }
    }).finally(() => { if (mounted) setLoading(false) })
    const expired = () => {
      setUser(null)
      setMessage('Your session ended. Sign in to return to your work.')
    }
    window.addEventListener('zig-session-expired', expired)
    return () => { mounted = false; window.removeEventListener('zig-session-expired', expired) }
  }, [])

  async function logout() {
    setMessage('')
    try {
      const result = await api<{ url: string }>('/api/auth/logout', jsonRequest('POST', {}))
      sessionStorage.removeItem(returnKey)
      window.location.assign(result.url)
    } catch (error) { setMessage((error as Error).message) }
  }

  if (user) return <App account={user.account} onLogout={user.signInRequired ? logout : undefined} authMessage={message} />
  return <main className="signin-shell"><section className="signin-card">
    <img className="zig-logo signin-logo" src={logo} alt="The Zig Group" />
    <h1>Cost management</h1>
    <p>Review spend, renewals and forecasts in your ZigOS workspace.</p>
    {loading ? <p role="status">Checking your session…</p> : <>
      {message && <p className="notice error" role="alert">{message}</p>}
      {signInUnavailable ? <button className="button primary" onClick={() => window.location.reload()}>Try again</button>
        : <a className="button primary" href="/api/auth/login" onClick={() => {
        if (window.location.hash) sessionStorage.setItem(returnKey, window.location.hash)
      }}>Sign in with ZigOS <ArrowRight size={17} /></a>}
    </>}
  </section></main>
}
