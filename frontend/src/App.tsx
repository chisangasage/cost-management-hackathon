import { useEffect, useState } from 'react'
import { QueryClientProvider, useQuery } from '@tanstack/react-query'
import { useLiveQuery } from '@tanstack/react-db'
import { ArrowLeft, ArrowUpRight, CircleAlert, Plus, RefreshCw, Wallet } from 'lucide-react'
import { AppSidebar, navigation, type ThemeChoice } from '@/components/app-sidebar'
import { SidebarInset, SidebarProvider, SidebarTrigger } from '@/components/ui/sidebar'
import { Toaster, toast } from '@/components/ui/toast'
import { TooltipProvider } from '@/components/ui/tooltip'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { queryClient, refreshSubscriptions, subscriptions, upsertSubscription } from '@/lib/data'
import { CloudView, Roadmap } from './features/cloud/CloudSpend'
import { PredictiveAnalytics } from './features/cloud/PredictiveAnalytics'
import { Overview } from './features/costs/CostDashboard'
import { Register, SubscriptionDetails, SubscriptionDialog } from './features/register/SubscriptionRegister'
import { Renewals } from './features/renewals/Renewals'
import { Ask } from './features/ask/Ask'
import { api, type AuditEvent, type Meta, type Subscription } from './subscriptions'

// Old links (#subscriptions/12, #cloud) now live under the Spend page's tabs.
const legacy = (route: string) => route.startsWith('subscriptions') || route === 'cloud' ? `spend/${route}` : route
const getRoute = () => legacy(window.location.hash.slice(1) || 'overview')
const storedTheme = (): ThemeChoice => {
  const saved = localStorage.getItem('zigos-theme')
  return saved === 'light' || saved === 'dark' ? saved : 'system'
}
const resolveTheme = (choice: ThemeChoice) => choice === 'system' ? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : choice

export default function App() {
  return <QueryClientProvider client={queryClient}>
    <TooltipProvider>
      <Toaster>
        <Workspace />
      </Toaster>
    </TooltipProvider>
  </QueryClientProvider>
}

function Workspace() {
  const [route, setRoute] = useState(getRoute)
  const [theme, setTheme] = useState<ThemeChoice>(storedTheme)
  const [flagged, setFlagged] = useState(false)
  const [form, setForm] = useState<{ row: Subscription | null } | null>(null)
  const meta = useQuery({ queryKey: ['meta'], queryFn: () => api<Meta>('/meta') })
  const inbox = useQuery({ queryKey: ['inbox'], queryFn: () => api<AuditEvent[]>('/renewals/inbox') })
  const { data: rows = [], isLoading } = useLiveQuery(q => q.from({ row: subscriptions }).orderBy(({ row }) => row.name))

  useEffect(() => {
    const update = () => {
      const next = getRoute()
      if (next !== window.location.hash.slice(1)) history.replaceState(null, '', `#${next}`)
      setRoute(next); window.scrollTo(0, 0)
    }
    update()
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  useEffect(() => {
    document.documentElement.dataset.theme = resolveTheme(theme)
    if (theme === 'system') localStorage.removeItem('zigos-theme')
    else localStorage.setItem('zigos-theme', theme)
  }, [theme])

  const [section, spendTab = 'subscriptions', detailId] = route.split('/')
  const current = navigation.find(item => item.id === section)
  const selectedId = section === 'spend' && spendTab === 'subscriptions' && detailId ? Number(detailId) : NaN
  const selected = rows.find(row => row.id === selectedId)
  const canEdit = meta.data?.can_edit ?? false
  const renewalsDue = rows.filter(row => ['due', 'overdue'].includes(row.renewal_status)).length
  const subtitle = {
    spend: spendTab === 'cloud' ? 'Azure usage, budget risks and forecast evidence.' : 'Paid tools and licences outside Azure: owners, seats and renewal dates.',
    renewals: 'What renews next, and what to cut first.',
    ask: 'Questions about what The Zig pays for, answered from this workspace.',
    'coming-soon': 'Planned integrations and capabilities.',
  }[section]
  const error = meta.error ?? inbox.error

  async function refresh() {
    await Promise.all([refreshSubscriptions(), queryClient.invalidateQueries()])
  }

  async function saved(row: Subscription, created: boolean) {
    setForm(null)
    await upsertSubscription(row)
    toast.add({ title: created ? 'Subscription added' : 'Subscription updated', description: row.name, type: 'success' })
    window.location.hash = `spend/subscriptions/${row.id}`
    void queryClient.invalidateQueries({ queryKey: ['inbox'] })
  }
  const register = canEdit && <button className="button primary" onClick={() => setForm({ row: null })}><Plus size={17} /> Add subscription</button>

  return <SidebarProvider>
    <AppSidebar section={section} renewalsDue={renewalsDue} theme={theme} setTheme={setTheme} />
    <SidebarInset className="min-w-0 bg-[var(--bg)]">
      <header className="topbar sticky top-0 z-10">
        <div><SidebarTrigger className="-ml-1" /><span>Workspace</span><span className="muted">/</span><strong>{current?.text ?? 'Overview'}</strong></div>
      </header>
      <main className="content w-full">
        {error && <div className="notice error" role="alert">{(error as Error).message} <button className="text-button" onClick={refresh}><RefreshCw size={15} /> Retry</button></div>}
        {(isLoading || meta.isLoading) && !error && <p className="empty" role="status">Loading…</p>}
        {meta.data && <>
          {section === 'overview' ? <header className="hero">
            <div className="mosaic" aria-hidden="true"><i /><i /><i /><i /><i /><i /><i /><i /><i /></div>
            <span className="eyebrow"><Wallet size={15} /> FINANCE WORKSPACE</span>
            <h1>Cost intelligence<span>.</span></h1>
            <p>Track what The Zig pays for and decide what to renew before the next bill.</p>
            {register}
          </header> : <header className="page-header"><div>
            {selected && <a className="text-button" href="#spend/subscriptions"><ArrowLeft size={14} /> Back to subscriptions</a>}
            <h1>{selected?.name ?? current?.text ?? 'Page unavailable'}</h1><p>{selected ? `${selected.provider} · Subscription details` : subtitle}</p>
          </div>{section === 'spend' && spendTab === 'subscriptions' && !selected && register}</header>}
          {meta.data.data_mode === 'demo' && <div className="demo-note"><CircleAlert size={16} /><span>Sample data: costs, seats and renewal dates are examples.</span></div>}
          {section === 'overview' && <Overview rows={rows} onFlags={() => { setFlagged(true); window.location.hash = 'spend/subscriptions' }} />}
          {section === 'spend' && !selected && <Tabs value={spendTab} onValueChange={value => { window.location.hash = `spend/${value}` }} className="spend-tabs">
            <TabsList><TabsTrigger value="subscriptions">Subscriptions</TabsTrigger><TabsTrigger value="cloud">Cloud</TabsTrigger></TabsList>
            <TabsContent value="subscriptions">{detailId
              ? <p className="empty">Subscription not found. <a href="#spend/subscriptions">Back to subscriptions <ArrowUpRight size={14} /></a></p>
              : <Register rows={rows} flagged={flagged} setFlagged={setFlagged} canEdit={canEdit} onEdit={row => setForm({ row })} />}</TabsContent>
            <TabsContent value="cloud"><CloudView meta={meta.data} /></TabsContent>
          </Tabs>}
          {section === 'spend' && selected && <SubscriptionDetails row={selected} canEdit={canEdit} onEdit={() => setForm({ row: selected })} onSaved={row => saved(row, false)} />}
          {section === 'renewals' && <Renewals rows={rows} events={inbox.data ?? []} canEdit={canEdit} refresh={refresh} onEdit={row => setForm({ row })} />}
          {section === 'ask' && <Ask />}
          {section === 'predictive-analytics' && <PredictiveAnalytics demo={meta.data.data_mode === 'demo'} />}
          {section === 'coming-soon' && <Roadmap />}
          {form && <SubscriptionDialog row={form.row} rows={rows} onClose={() => setForm(null)} onSaved={row => saved(row, !form.row)} />}
        </>}
      </main>
    </SidebarInset>
  </SidebarProvider>
}
