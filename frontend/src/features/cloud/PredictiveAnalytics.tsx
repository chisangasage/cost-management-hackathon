import { useEffect, useState } from 'react'
import { Clock3, Radar } from 'lucide-react'
import { api, formatDate, jsonRequest, money } from '../../subscriptions'
import { DeploymentWatchlist, type Deployment, type DeploymentEstimation, type DeploymentSummary } from './DeploymentWatchlist'
import { BudgetWarningReview, type BudgetWarning } from './BudgetWarningReview'
import { TablePagination, useTablePages } from './TablePagination'

type Period = 7 | 30
type GroupForecast = {
  id: string; resource_group: string; subscription: string; currency: string | null; status: string;
  forecast: number | null; month_end: number | null; budget: number | null; budget_source: string | null;
  model: string | null; wape_pct: number | null; cost_source: string | null; cost_data_through: string | null;
}
type Scan = {
  period: Period; finished_at: number; groups: number; forecast_start: string; forecast_end: string;
  chronos_available: boolean; rows: GroupForecast[]; subscriptions: { id?: string; name: string; groups: number | null; issues: string[] }[];
  cost_export_issue?: string | null;
  azure_identity?: 'service_principal' | null;
  billing_coverage?: { subscription_id: string; subscription: string; status: string; from_date: string; through_date: string;
    queried_days: number; last_reported_date: string | null; rows: number; totals: Record<string, string> }[];
}
type ScanState = {
  attempt: { status: string; period: Period; error?: string } | null;
  schedule: { period: Period; next_at: number; ends_at: number } | null;
  last_scan: Scan | null;
  deployments?: Deployment[];
  deployment_summary?: DeploymentSummary;
  deployment_estimation?: DeploymentEstimation;
  budget_warnings?: BudgetWarning[];
}

const endpoint = '/intelligence/tenant-scans'
const azureViews = [
  { id: '', name: 'Scan results' }, { id: 'deployments', name: 'Deployments' },
  { id: 'warnings', name: 'Budget warnings' }, { id: 'coverage', name: 'Coverage' },
]
const labels: Record<string, string> = {
  projected_overrun: 'Projected over budget', projected_near_budget: 'Near budget', forecast_ready: 'Forecast available',
  insufficient_history: 'Insufficient history', billing_unavailable: 'Billing unavailable', stale_history: 'Billing data out of date',
}
const localTime = (timestamp: number) => new Intl.DateTimeFormat('en-GB', {
  dateStyle: 'medium', timeStyle: 'short',
}).format(timestamp * 1000)
const showMoney = (amount: number | null, currency: string | null) => currency ? money(amount, currency) : '—'
const risky = (row: GroupForecast) => row.status === 'projected_overrun' || row.status === 'projected_near_budget'
const billingLabels: Record<string, string> = {
  collected: 'Collected', group_only: 'Group totals collected', no_cost_rows: 'No rows in latest request',
  denied: 'Access denied', unauthorized: 'Authentication failed', rate_limited: 'Rate limited', unavailable: 'Unavailable',
}

function ScanResults({ scan }: { scan: Scan }) {
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('all')
  const query = search.trim().toLowerCase()
  const visible = scan.rows.filter(row => (filter === 'all' || (filter === 'flagged' ? risky(row) : row.forecast !== null))
    && `${row.resource_group} ${row.subscription}`.toLowerCase().includes(query))
  const pages = useTablePages(visible)
  return <section className="panel" aria-labelledby="scan-results">
    <div className="panel-heading"><div><h2 id="scan-results">Last scan results</h2>
      <p>{localTime(scan.finished_at)} · {formatDate(scan.forecast_start)} to {formatDate(scan.forecast_end)}</p></div>
      <span className="chip">{scan.period}-day forecast</span>
    </div>
    <ul className="scan-metrics">
      <li><strong>{scan.groups}</strong> resource groups</li>
      <li><strong>{scan.rows.filter(row => row.forecast !== null).length}</strong> forecasts available</li>
      <li><strong>{scan.rows.filter(risky).length}</strong> budget flags</li>
    </ul>
    <div className="scan-table-tools">
      <label className="scan-filter">Find resource group or subscription
        <input type="search" value={search} onChange={event => { setSearch(event.target.value); pages.reset() }} />
      </label>
      <label>Show results<select value={filter} onChange={event => { setFilter(event.target.value); pages.reset() }}>
        <option value="all">All results</option><option value="flagged">Budget flags</option><option value="forecast">With a forecast</option>
      </select></label>
      <TablePagination {...pages.controls} />
    </div>
    {visible.length > 0 ? <div className="table-scroll scan-results-table"><table>
      <thead><tr><th>Resource group</th><th>{scan.period}-day forecast</th><th>Projected month end</th><th>Budget</th><th>Result</th></tr></thead>
      <tbody>{pages.rows.map(row => <tr key={row.id}>
        <td><strong>{row.resource_group}</strong><small>{row.subscription}</small></td>
        <td>{showMoney(row.forecast, row.currency)}{row.model && <small>{row.model}{row.wape_pct !== null && ` · ${row.wape_pct}% test error`}</small>}</td>
        <td>{showMoney(row.month_end, row.currency)}{row.cost_data_through && <small>{row.cost_source} · through {formatDate(row.cost_data_through)}</small>}</td>
        <td>{showMoney(row.budget, row.currency)}{row.budget_source && <small>{row.budget_source}</small>}</td>
        <td><span className={`chip ${risky(row) ? 'warning' : ''}`}>{labels[row.status]}</span></td>
      </tr>)}</tbody>
    </table></div> : <p className="empty">{query || filter !== 'all' ? 'No resource groups match these filters.' : 'The scan returned no resource groups.'}</p>}
  </section>
}

function AzureCoverage({ scan }: { scan: Scan }) {
  const billing = scan.billing_coverage ?? []
  const accounts = scan.subscriptions.map(subscription => ({ ...subscription,
    billing: billing.find(row => subscription.id ? row.subscription_id === subscription.id : row.subscription === subscription.name),
  }))
  const listed = new Set(accounts.map(account => account.billing?.subscription_id))
  billing.filter(row => !listed.has(row.subscription_id)).forEach(row => {
    accounts.push({ id: row.subscription_id, name: row.subscription, groups: null, issues: [], billing: row })
  })
  const pages = useTablePages(accounts)
  return <section className="panel" aria-labelledby="azure-coverage-title">
    <div className="panel-heading"><div><h2 id="azure-coverage-title">Azure subscription coverage</h2>
      {billing.length > 0 && <p>Billing window · {formatDate(billing[0].from_date)} to {formatDate(billing[0].through_date)}</p>}</div></div>
    {accounts.length > 0 ? <>
      <div className="scan-table-tools"><TablePagination {...pages.controls} /></div>
      <div className="table-scroll"><table>
        <thead><tr><th>Subscription</th><th>Inventory</th><th>Billing sync</th><th>Reported through</th><th>Collected costs</th></tr></thead>
        <tbody>{pages.rows.map(account => <tr key={account.id ?? account.name}>
          <td><strong>{account.name}</strong>{account.issues.length > 0 && <small>{account.issues.join(' · ')}</small>}</td>
          <td>{account.groups === null ? 'Inventory unavailable' : `${account.groups} resource groups`}</td>
          <td>{account.billing ? <>{billingLabels[account.billing.status] ?? account.billing.status}<small>{account.billing.queried_days} days queried</small></> : '—'}</td>
          <td>{formatDate(account.billing?.last_reported_date ?? null)}</td>
          <td>{account.billing?.rows ? Object.entries(account.billing.totals).map(([currency, amount]) =>
            <div key={currency}>{money(Number(amount), currency)} {currency}</div>) : '—'}</td>
        </tr>)}</tbody>
      </table></div>
    </> : <p className="empty">This scan has no recorded subscription coverage.</p>}
  </section>
}

export function PredictiveAnalytics({ canOperate, view }: { canOperate: boolean; view?: string }) {
  const [period, setPeriod] = useState<Period>(30)
  const [state, setState] = useState<ScanState | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const active = state?.attempt?.status === 'queued' || state?.attempt?.status === 'running'
  const schedule = state?.schedule
  const activeView = azureViews.find(item => item.id === view)?.id ?? ''

  useEffect(() => {
    let mounted = true
    let timer: number | undefined
    async function refresh() {
      try {
        const status = await api<ScanState>(endpoint)
        if (mounted) setState(status)
      } catch (error) {
        if (mounted) setError((error as Error).message)
      } finally {
        if (mounted) timer = window.setTimeout(refresh, active || pending ? 2000 : 5000)
      }
    }
    void refresh()
    return () => { mounted = false; window.clearTimeout(timer) }
  }, [active, pending])

  async function scanNow() {
    setError('')
    setPending(true)
    try {
      await api(endpoint, jsonRequest('POST', { period }))
      setState(await api<ScanState>(endpoint))
    } catch (error) {
      setError((error as Error).message)
    } finally {
      setPending(false)
    }
  }

  return <div className="stack azure-forecast-workspace">
    <section className="panel scan-panel" aria-labelledby="scan-azure">
      <div className="scan-command">
        <div className="scan-title"><span className="panel-icon"><Radar size={18} aria-hidden="true" /></span><h2 id="scan-azure">Scan Azure resource groups</h2></div>
        {canOperate && <div className="scan-controls">
          <label>Forecast period<select value={period} onChange={event => setPeriod(Number(event.target.value) as Period)}>
            <option value="7">Next 7 days</option><option value="30">Next 30 days</option>
          </select></label>
          <button className="button primary scan-button" disabled={active || pending} onClick={() => void scanNow()}><Radar size={18} />{active ? 'Scanning Azure…' : 'Scan now'}</button>
        </div>}
      </div>
      <div className="scan-schedule">
        <Clock3 size={15} aria-hidden="true" />
        <strong>Automatic scans every 6 hours</strong>
        {schedule && <span>Next {localTime(schedule.next_at)} · {schedule.period}-day forecast</span>}
      </div>
      {active && <p className="method-note" role="status">Preparing a {state?.attempt?.period}-day forecast.</p>}
      {(error || state?.attempt?.error) && <p className="notice error" role="alert">{error || state?.attempt?.error}</p>}
    </section>
    <nav className="tab-nav azure-forecast-views" aria-label="Azure forecast views">{azureViews.map(item =>
      <a key={item.id} href={`#predictive-analytics/azure${item.id ? `/${item.id}` : ''}`} aria-current={activeView === item.id ? 'page' : undefined}>
        {item.name}</a>)}</nav>
    <div hidden={activeView !== ''}>{state?.last_scan ? <ScanResults scan={state.last_scan} /> : <p className="empty" role="status">
      {state ? 'Completed results will appear here after the first scan.' : 'Loading scan results…'}</p>}</div>
    <div hidden={activeView !== 'warnings'}><BudgetWarningReview canOperate={canOperate} warnings={state?.budget_warnings ?? []} onReview={updated => setState(current => current && ({
      ...current, budget_warnings: current.budget_warnings?.map(row => row.id === updated.id ? updated : row),
    }))} /></div>
    <div hidden={activeView !== 'deployments'}><DeploymentWatchlist deployments={state?.deployments ?? []} summary={state?.deployment_summary}
      estimation={state?.deployment_estimation} exportIssue={state?.last_scan?.cost_export_issue} /></div>
    <div hidden={activeView !== 'coverage'}>{state?.last_scan ? <AzureCoverage scan={state.last_scan} /> : <p className="empty" role="status">
      {state ? 'Subscription coverage will appear after the first scan.' : 'Loading subscription coverage…'}</p>}</div>
  </div>
}
