import { useCallback, useEffect, useState } from 'react'
import { ArrowLeft, ArrowUpRight, Bell, Boxes, CircleAlert, Cloud, LayoutDashboard, Moon, Plus, Radar, RefreshCw, Sparkles, Sun, Wallet } from 'lucide-react'
import { CloudView, Roadmap } from './features/cloud/CloudSpend'
import { PredictiveAnalytics } from './features/cloud/PredictiveAnalytics'
import { Overview } from './features/costs/CostDashboard'
import { Register, SubscriptionDetails, SubscriptionDialog } from './features/register/SubscriptionRegister'
import { Renewals } from './features/renewals/Renewals'
import { api, type AuditEvent, type Meta, type Subscription } from './subscriptions'

const navigation = [
  { id: 'overview', text: 'Overview', icon: LayoutDashboard },
  { id: 'subscriptions', text: 'Subscriptions', icon: Boxes },
  { id: 'renewals', text: 'Renewals', icon: Bell },
  { id: 'cloud', text: 'Cloud spend', icon: Cloud },
  { id: 'predictive-analytics', text: 'Predictive Analytics', icon: Radar },
  { id: 'coming-soon', text: 'Coming soon', icon: Sparkles },
]
type Workspace = { meta: Meta; rows: Subscription[]; inbox: AuditEvent[] }

const getRoute = () => window.location.hash.slice(1) || 'overview'

export default function App() {
  const [route, setRoute] = useState(getRoute)
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme ?? 'light')
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  const [error, setError] = useState('')
  const [flagged, setFlagged] = useState(false)
  const [form, setForm] = useState<{ row: Subscription | null } | null>(null)
  const [message, setMessage] = useState('')
  const [refreshing, setRefreshing] = useState(false)

  const refresh = useCallback(async () => {
    setRefreshing(true); setError('')
    try {
      const [meta, rows, inbox] = await Promise.all([api<Meta>('/meta'), api<Subscription[]>('/subscriptions'), api<AuditEvent[]>('/renewals/inbox')])
      setWorkspace({ meta, rows, inbox })
    } catch (err) { setError((err as Error).message) }
    finally { setRefreshing(false) }
  }, [])
  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => {
    const update = () => { setRoute(getRoute()); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  useEffect(() => {
    if (!message) return
    const timer = setTimeout(() => setMessage(''), 4500)
    return () => clearTimeout(timer)
  }, [message])
  const section = route.split('/')[0]
  const current = navigation.find(item => item.id === section)
  const selectedId = section === 'subscriptions' ? Number(route.split('/')[1]) : NaN
  const selected = workspace?.rows.find(row => row.id === selectedId)
  const subtitle = {
    subscriptions: 'Manage recurring commitments, ownership and renewal dates.',
    renewals: 'Check upcoming renewals and review the reminder inbox.',
    cloud: 'Azure usage, budget risks and forecast evidence.',
    'coming-soon': 'Planned integrations and capabilities.',
  }[section]

  function toggleTheme() {
    const next = theme === 'dark' ? 'light' : 'dark'
    document.documentElement.dataset.theme = next
    localStorage.setItem('zigos-theme', next)
    setTheme(next)
  }

  async function saved(row: Subscription) {
    setForm(null)
    setMessage('Subscription updated.')
    setWorkspace(previous => previous && { ...previous, rows: [...previous.rows.filter(item => item.id !== row.id), row].sort((a, b) => a.name.localeCompare(b.name)) })
    window.location.hash = `subscriptions/${row.id}`
    await refresh()
  }

  return <div className="shell">
    <aside className="sidebar">
      <a href="#overview" className="brand"><span className="brand-mark">Z</span><div><strong>ZigOS<span>.</span></strong><small>THE ZIG GROUP</small></div></a>
      <div className="sidebar-content"><span className="nav-caption">COST MGMT MONITORING</span><nav aria-label="Workspace">
        {navigation.map(({ id, text, icon: Icon }) => <a href={`#${id}`} key={id} aria-current={section === id ? 'page' : undefined}
          onClick={() => { if (id === 'subscriptions') setFlagged(false) }}><Icon size={19} /><span>{text}</span>
          {id === 'renewals' && !!workspace?.rows.some(row => ['due', 'overdue'].includes(row.renewal_status)) &&
            <small>{workspace.rows.filter(row => ['due', 'overdue'].includes(row.renewal_status)).length}</small>}</a>)}
      </nav></div>
      <div className="workspace-footer"><span className="online-dot" /><div><strong>The Zig</strong><small>{workspace?.meta.data_mode === 'live' ? 'Live workspace' : 'Demo workspace'}</small></div></div>
    </aside>
    <div className="main-shell">
      <header className="topbar"><div><span>Workspace</span><span className="muted">/</span><strong>{current?.text ?? 'Overview'}</strong></div>
        <div>{workspace && <span className="mode"><i />{workspace.meta.data_mode === 'demo' ? 'SAMPLE DATA' : 'LIVE DATA'}</span>}
          <button className="icon-button" aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'} onClick={toggleTheme}>{theme === 'dark' ? <Sun size={19} /> : <Moon size={19} />}</button>
        </div></header>
      <main className="content">
        {error && <div className="notice error" role="alert">{error} <button className="text-button" onClick={refresh} disabled={refreshing}><RefreshCw size={15} /> Retry</button></div>}
        {!workspace && !error && <p className="empty" role="status">Loading workspace…</p>}
        {message && <div className="toast" role="status">{message}</div>}
        {workspace && <>
          {section === 'overview' ? <header className="hero">
            <div className="mosaic" aria-hidden="true"><i /><i /><i /><i /><i /><i /><i /><i /><i /></div>
            <span className="eyebrow"><Wallet size={15} /> FINANCE WORKSPACE</span>
            <h1>Cost intelligence<span>.</span></h1>
            <p>Track what The Zig pays for and decide what to renew before the next bill.</p>
            {workspace.meta.can_edit && <button className="button primary" onClick={() => setForm({ row: null })}><Plus size={17} /> Register subscription</button>}
          </header> : <header className="page-header"><div>
            {selected && <a className="text-button" href="#subscriptions"><ArrowLeft size={14} /> Back to subscriptions</a>}
            <h1>{selected?.name ?? current?.text ?? 'Page unavailable'}</h1><p>{selected ? `${selected.provider} · Subscription details` : subtitle}</p>
          </div>{section === 'subscriptions' && !selected && workspace.meta.can_edit && <button className="button primary" onClick={() => setForm({ row: null })}><Plus size={17} /> Register subscription</button>}</header>}
          {workspace.meta.data_mode === 'demo' && <div className="demo-note"><CircleAlert size={16} /><span>Demo workspace · Sample costs, seats and renewal dates.</span></div>}
          {section === 'overview' && <Overview rows={workspace.rows} onFlags={() => { setFlagged(true); window.location.hash = 'subscriptions' }} />}
          {section === 'subscriptions' && (selected
            ? <SubscriptionDetails row={selected} canEdit={workspace.meta.can_edit} onEdit={() => setForm({ row: selected })} onSaved={saved} />
            : Number.isNaN(selectedId) ? <Register rows={workspace.rows} flagged={flagged} setFlagged={setFlagged} />
            : <p className="empty">Subscription was not found. <a href="#subscriptions">Open the register <ArrowUpRight size={14} /></a></p>)}
          {section === 'renewals' && <Renewals rows={workspace.rows} events={workspace.inbox} canEdit={workspace.meta.can_edit} refresh={refresh} />}
          {section === 'cloud' && <CloudView meta={workspace.meta} />}
          {section === 'predictive-analytics' && <PredictiveAnalytics demo={workspace.meta.data_mode === 'demo'} />}
          {section === 'coming-soon' && <Roadmap />}
          {form && <SubscriptionDialog row={form.row} rows={workspace.rows} onClose={() => setForm(null)} onSaved={saved} />}
        </>}
      </main>
    </div>
  </div>
}
