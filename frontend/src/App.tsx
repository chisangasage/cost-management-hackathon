import { lazy, Suspense, useCallback, useEffect, useState } from 'react'
import { ArrowLeft, ArrowRight, ArrowUpRight, Bell, Boxes, Cloud, LayoutDashboard, LogOut, Menu, Moon, Plug, Plus, Radar, RefreshCw, Sparkles, Sun, X } from 'lucide-react'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { ChatSkeleton, PageSkeleton } from '@/components/skeletons'
import { WorkspaceAccess } from '@/lib/access'
import { queryClient } from '@/lib/data'
import { CloudView } from './features/cloud/CloudSpend'
import { ForecastAccuracy } from './features/cloud/ForecastAccuracy'
import { PredictiveAnalytics } from './features/cloud/PredictiveAnalytics'
import { Overview } from './features/costs/CostDashboard'
import { Register, SubscriptionDetails, SubscriptionDialog, type SubscriptionDraft } from './features/register/SubscriptionRegister'
import { AzureSubscriptions } from './features/register/ConnectedSubscriptions'
import { Renewals } from './features/renewals/Renewals'
import { CostAllocation, Integrations, LicenseEvidence, LinkedEvidence } from './WorkspaceData'
import { DeliveryHistory, ForecastPlanning, RiskQueue, Runway } from './ForecastWorkbench'
import { api, type Account, type AuditEvent, type Meta, type MicrosoftLicenses, type Subscription, type WorkspaceSpend } from './subscriptions'
import logo from './assets/zig-logo.png'

const Ask = lazy(() => import('./features/ask/Ask').then(module => ({ default: module.Ask })))

type Workspace = { meta: Meta; rows: Subscription[]; inbox: AuditEvent[] }
type Tab = { path: string; name: string }
const forecastTabs: Tab[] = [
  { path: 'predictive-analytics', name: 'Risk queue' },
  { path: 'predictive-analytics/azure', name: 'Azure forecasts' },
  { path: 'predictive-analytics/accuracy', name: 'Forecast Accuracy' },
  { path: 'predictive-analytics/runway', name: 'Credit and quota runway' },
  { path: 'predictive-analytics/planning', name: 'Spend planning' },
]
const getRoute = () => window.location.hash.slice(1) || 'overview'

function Tabs({ route, tabs }: { route: string; tabs: Tab[] }) {
  return <nav className="tab-nav" aria-label="Section views">{tabs.map(tab =>
    <a key={tab.path} href={`#${tab.path}`} aria-current={route === tab.path ? 'page' : undefined}>{tab.name}</a>
  )}</nav>
}

export default function App({ account, onLogout, authMessage }: { account: Account; onLogout?: () => Promise<void>; authMessage: string }) {
  const [route, setRoute] = useState(getRoute)
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme ?? 'light')
  const [navOpen, setNavOpen] = useState(false)
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  const [error, setError] = useState('')
  const [flagged, setFlagged] = useState(false)
  const [form, setForm] = useState<{ row: Subscription | null; draft?: SubscriptionDraft } | null>(null)
  const [message, setMessage] = useState('')
  const [refreshing, setRefreshing] = useState(false)
  const [spend, setSpend] = useState<WorkspaceSpend | null>(null)
  const [licenses, setLicenses] = useState<MicrosoftLicenses | null>(null)
  const [sourceError, setSourceError] = useState('')
  const [sourcesLoading, setSourcesLoading] = useState(false)
  const all = account.scopes.includes('workspace')
  const owner = account.scopes.includes('owned')
  const department = account.scopes.includes('departments')
  const admin = account.scopes.includes('integrations')
  const operate = account.scopes.includes('contracts') || admin

  const navigation = [
    { id: 'overview', text: 'Overview', icon: LayoutDashboard, visible: true },
    { id: 'subscriptions', text: 'Subscriptions', icon: Boxes, visible: all || owner },
    { id: 'renewals', text: 'Renewals', icon: Bell, visible: all || owner },
    { id: 'cloud', text: 'Spend', icon: Cloud, visible: all || department },
    { id: 'predictive-analytics', text: 'Forecasts', icon: Radar, visible: all || owner },
    { id: 'integrations', text: 'Integrations', icon: Plug, visible: all },
    { id: 'ask', text: 'Ask', icon: Sparkles, visible: all },
  ].filter(item => item.visible)
  const [routed, page, view] = route.split('/')
  const current = navigation.find(item => item.id === routed) ?? navigation[0]
  const section = current.id
  const selected = section === 'subscriptions' ? workspace?.rows.find(row => row.id === Number(page)) : undefined

  const refreshSources = useCallback(async () => {
    if (!all) return
    setSourcesLoading(true)
    setSourceError('')
    await Promise.all([
      api<WorkspaceSpend>('/intelligence/workspace-spend').then(setSpend).catch(() => setSourceError('Reported costs could not be refreshed.')),
      api<MicrosoftLicenses>('/intelligence/microsoft-licenses').then(setLicenses)
        .catch(() => setLicenses(previous => previous?.as_of ? { ...previous, status: 'cached' } : { status: 'unavailable', as_of: null, rows: [] })),
    ])
    setSourcesLoading(false)
  }, [all])

  const refresh = useCallback(async () => {
    setRefreshing(true)
    setError('')
    try {
      const [meta, rows, inbox] = await Promise.all([api<Meta>('/meta'), api<Subscription[]>('/subscriptions'), api<AuditEvent[]>('/renewals/inbox')])
      setWorkspace({ meta, rows, inbox })
    } catch (err) { setError((err as Error).message) }
    finally { setRefreshing(false) }
  }, [])
  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => { void refreshSources() }, [refreshSources])
  useEffect(() => {
    const changed = () => { void refresh(); void refreshSources() }
    window.addEventListener('zig-subscriptions-changed', changed)
    return () => {
      window.removeEventListener('zig-subscriptions-changed', changed)
      queryClient.clear()
    }
  }, [refresh, refreshSources])
  useEffect(() => {
    const update = () => { setRoute(getRoute()); setNavOpen(false); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  useEffect(() => {
    if (!message) return
    const timer = setTimeout(() => setMessage(''), 4500)
    return () => clearTimeout(timer)
  }, [message])
  useEffect(() => { document.title = `${current.text} | ZigOS Cost Management` }, [current.text])

  function toggleTheme() {
    const next = theme === 'dark' ? 'light' : 'dark'
    document.documentElement.dataset.theme = next
    localStorage.setItem('zigos-theme', next)
    setTheme(next)
  }

  async function saved(row: Subscription) {
    setMessage(form && !form.row ? 'Subscription added.' : 'Subscription updated.')
    setForm(null)
    setWorkspace(previous => previous && { ...previous, rows: [...previous.rows.filter(item => item.id !== row.id), row].sort((a, b) => a.name.localeCompare(b.name)) })
    window.location.hash = `subscriptions/${row.id}`
    await refresh()
  }

  const due = workspace?.rows.filter(row => ['due', 'overdue'].includes(row.renewal_status)).length ?? 0
  const canEdit = !!workspace?.meta.can_edit
  const owns = (row: Subscription) => !!account.entra_subject && row.owner_subject === account.entra_subject
  const edit = (row: Subscription) => setForm({ row })
  return <WorkspaceAccess.Provider value={{ account, meta: workspace?.meta }}><div className="shell">
    <a className="skip-link" href="#main-content" onClick={event => {
      event.preventDefault()
      document.getElementById('main-content')?.focus()
    }}>Skip to content</a>
    <aside className="sidebar">
      <div className="brand-row"><a href="#overview" className="brand" onClick={() => setNavOpen(false)}>
        <img className="zig-logo" src={logo} alt="The Zig Group" width="39" height="33" /><strong>Cost Management</strong>
      </a><button className="icon-button menu-toggle" aria-label={navOpen ? 'Close navigation' : 'Open navigation'}
        aria-controls="workspace-navigation" aria-expanded={navOpen} onClick={() => setNavOpen(!navOpen)}>{navOpen ? <X size={20} /> : <Menu size={20} />}</button></div>
      <nav aria-label="Workspace" id="workspace-navigation" className={`primary-nav ${navOpen ? 'is-open' : ''}`}>
        {navigation.map(({ id, text, icon: Icon }) => <a href={`#${id}`} key={id} aria-current={section === id ? 'page' : undefined}
          onClick={() => { setNavOpen(false); if (id === 'subscriptions') setFlagged(false) }}><Icon size={18} aria-hidden="true" /><span>{text}</span>
          {id === 'renewals' && due > 0 && <small>{due}</small>}</a>)}
      </nav>
      <div className="workspace-footer"><span className="online-dot" /><div><strong>The Zig</strong>
        <small>Cost Management</small></div></div>
    </aside>
    <div className="main-shell">
      <header className="topbar"><div><strong>{current.text}</strong></div>
        <div><span className="mode"><i />Live data</span>
          {onLogout && <Popover>
            <PopoverTrigger className="account-menu" aria-label="Your ZigOS account">{account.name}</PopoverTrigger>
            <PopoverContent align="end" className="w-60">
              <strong>{account.name}</strong>
              {account.email && <span className="text-muted-foreground break-all">{account.email}</span>}
              <button className="text-button" onClick={() => void onLogout()}><LogOut size={16} /> Sign out</button>
            </PopoverContent>
          </Popover>}
          <button className="icon-button" aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'} onClick={toggleTheme}>{theme === 'dark' ? <Sun size={19} /> : <Moon size={19} />}</button>
        </div></header>
      <main className="content" id="main-content" tabIndex={-1}>
        {(error || authMessage) && <div className="notice error" role="alert">{error || authMessage} {error &&
          <button className="text-button" onClick={refresh} disabled={refreshing}><RefreshCw size={15} /> Retry</button>}</div>}
        {!workspace && !error && <PageSkeleton />}
        {message && <div className="toast" role="status">{message}</div>}
        {workspace && <div key={section} className="workspace-transition">
          {section === 'overview' ? <header className="hero">
            <div className="mosaic" aria-hidden="true"><i /><i /><i /><i /><i /><i /><i /><i /><i /></div>
            <h1>Cost intelligence<span>.</span></h1>
            <p>{all ? 'Track what The Zig pays for and decide what to renew before the next bill.' : 'Review your assigned records and department spend.'}</p>
            <div className="hero-actions">{workspace.meta.can_edit && <button className="button primary" onClick={() => setForm({ row: null })}><Plus size={17} /> Add subscription</button>}
              {(all || owner) && <a className="button secondary" href="#predictive-analytics">Review risks <ArrowRight size={16} /></a>}</div>
          </header> : <header className="page-header"><div>
            {selected && <a className="text-button" href={selected.source === 'm365' && all ? '#cloud/microsoft-365' : '#subscriptions'}><ArrowLeft size={14} /> Back to subscriptions</a>}
            <h1>{selected?.name ?? current.text}</h1>
          </div>{section === 'subscriptions' && !page && workspace.meta.can_edit && <button className="button primary" onClick={() => setForm({ row: null })}><Plus size={17} /> Add subscription</button>}</header>}
          {section === 'overview' && (all ? <Overview rows={workspace.rows} spend={spend} licenses={licenses} error={sourceError}
            refreshing={refreshing || sourcesLoading} refresh={() => { void refresh(); void refreshSources() }}
            onFlags={() => { setFlagged(true); window.location.hash = 'subscriptions' }} />
            : <div className="stack">{owner && <><a className="action-row panel" href="#subscriptions">Your subscriptions <ArrowUpRight size={16} /></a>
              <a className="action-row panel" href="#renewals">Renewals due <strong>{due}</strong> <ArrowUpRight size={16} /></a></>}
              {department && <CostAllocation currencies={workspace.meta.currencies} departmentOnly />}</div>)}
          {section === 'subscriptions' && (selected
            ? <div className="stack"><SubscriptionDetails row={selected} canEdit={canEdit} canManage={canEdit || !!(workspace.meta.can_edit_owned && owns(selected))}
              showHolders={account.scopes.includes('contracts') || owns(selected)}
              onEdit={() => setForm({ row: selected })} onSaved={saved} /><LinkedEvidence row={selected} /></div>
            : !page || page === 'licenses' ? <div className="stack">
              {all && <Tabs route={route} tabs={[{ path: 'subscriptions', name: 'Register' }, { path: 'subscriptions/licenses', name: 'License evidence' }]} />}
              {all && page === 'licenses' ? <LicenseEvidence rows={workspace.rows} onLink={workspace.meta.can_edit ? (seat, existing) => setForm({ row: existing ?? null, draft: {
                license_key: seat.key, ...(!existing ? { provider: seat.key.startsWith('azure-devops') ? 'Azure DevOps' : 'Microsoft',
                  name: seat.name, category: 'Software licensing', pricing_basis: 'per_seat',
                  seats: (seat.enabled ?? seat.assigned) > 0 ? String(seat.enabled ?? seat.assigned) : '' } : {}),
              } }) : undefined} />
                : <><Register scope="all" rows={workspace.rows} flagged={flagged} setFlagged={setFlagged} canEdit={canEdit} onEdit={edit} />
                  {all && <AzureSubscriptions spend={spend} error={sourceError} />}</>}
            </div> : <p className="empty">Subscription was not found. <a href="#subscriptions">Open the register <ArrowUpRight size={14} /></a></p>)}
          {section === 'renewals' && <div className="stack"><Tabs route={route} tabs={[{ path: 'renewals', name: 'Renewal inbox' }, { path: 'renewals/delivery', name: 'Teams delivery' }]} />
            {page === 'delivery' ? <DeliveryHistory canRetry={admin} /> : <Renewals rows={workspace.rows} events={workspace.inbox} canEdit={workspace.meta.can_edit} refresh={refresh} onEdit={edit} />}</div>}
          {section === 'cloud' && <div className="stack">
            {all && <Tabs route={page === 'budgets' || page === 'estimate' ? 'cloud' : route} tabs={[
              { path: 'cloud', name: 'Cloud spend' },
              { path: 'cloud/subscriptions', name: 'Subscriptions' },
              { path: 'cloud/microsoft-365', name: 'Microsoft 365' },
              { path: 'cloud/allocation', name: 'Allocation' },
            ]} />}
            {!all || page === 'allocation' ? <CostAllocation currencies={workspace.meta.currencies} departmentOnly={!all} />
              : page === 'subscriptions' || page === 'microsoft-365' ? <Register key={page}
                scope={page === 'subscriptions' ? 'manual' : 'm365'} rows={workspace.rows} flagged={flagged}
                setFlagged={setFlagged} canEdit={canEdit} onEdit={edit} />
              : <CloudView meta={workspace.meta} view={page} />}
          </div>}
          {section === 'predictive-analytics' && <div className="stack">
            {all && <Tabs route={page === 'azure' ? 'predictive-analytics/azure' : forecastTabs.some(tab => tab.path === route) ? route : section} tabs={forecastTabs} />}
            {all && page === 'azure' ? <PredictiveAnalytics canOperate={operate} view={view} />
              : all && page === 'accuracy' ? <ForecastAccuracy />
              : all && page === 'runway' ? <Runway canManage={operate} />
              : all && page === 'planning' ? <ForecastPlanning currencies={workspace.meta.currencies} providers={workspace.meta.providers} canEdit={workspace.meta.can_edit_budget} />
                : <RiskQueue selected={page} canReview={account.scopes.includes('contracts') || owner} />}
          </div>}
          {section === 'integrations' && <Integrations canManage={admin} />}
          {section === 'ask' && <Suspense fallback={<ChatSkeleton />}><Ask name={account.name} /></Suspense>}
        </div>}
        {workspace && form && <SubscriptionDialog row={form.row} draft={form.draft} rows={workspace.rows} limited={!workspace.meta.can_edit} onClose={() => setForm(null)} onSaved={saved} />}
      </main>
    </div>
  </div></WorkspaceAccess.Provider>
}
