import { useEffect, useState } from 'react'
import { Clock3, Radar } from 'lucide-react'
import { api, formatDate, jsonRequest, money } from '../../subscriptions'
import { DeploymentWatchlist, type Deployment, type DeploymentSummary } from './DeploymentWatchlist'
import { ForecastAccuracy } from './ForecastAccuracy'
import { BudgetWarningReview, type BudgetWarning } from './BudgetWarningReview'

type Period = 7 | 30
type GroupForecast = {
  id: string; resource_group: string; subscription: string; currency: string | null; status: string;
  forecast: number | null; month_end: number | null; budget: number | null; budget_source: string | null;
  model: string | null; wape_pct: number | null; cost_source: string | null; cost_data_through: string | null;
}
type Scan = {
  period: Period; finished_at: number; groups: number; forecast_start: string; forecast_end: string;
  chronos_available: boolean; rows: GroupForecast[]; subscriptions: { name: string; groups: number | null; issues: string[] }[];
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
  teams_configured?: boolean;
  budget_warnings?: BudgetWarning[];
}

const endpoint = '/intelligence/tenant-scans'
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
  const query = search.trim().toLowerCase()
  const visible = scan.rows.filter(row => `${row.resource_group} ${row.subscription}`.toLowerCase().includes(query))
  return <section className="panel" aria-labelledby="scan-results">
    <div className="panel-heading"><div><h2 id="scan-results">Last scan results</h2>
      <p>{localTime(scan.finished_at)} · {formatDate(scan.forecast_start)} to {formatDate(scan.forecast_end)}</p></div>
      <span className="chip">{scan.period}-day forecast</span>
    </div>
    <div className="cost-totals">
      <div><span>Resource groups read</span><strong>{scan.groups}</strong></div>
      <div><span>Forecasts available</span><strong>{scan.rows.filter(row => row.forecast !== null).length}</strong></div>
      <div><span>Budget flags</span><strong>{scan.rows.filter(risky).length}</strong></div>
    </div>
    <details className="scan-coverage">
      <summary>Azure subscription coverage</summary>
      {scan.azure_identity === 'service_principal' && <p>Azure access uses the configured service principal.</p>}
      <ul>{scan.subscriptions.map(subscription => <li key={subscription.name}>
        <strong>{subscription.name}</strong> · {subscription.groups === null ? 'Inventory unavailable' : `${subscription.groups} resource groups`}
        {subscription.issues.length > 0 && <small>{subscription.issues.join(' · ')}</small>}
      </li>)}</ul>
    </details>
    {!!scan.billing_coverage?.length && <details className="scan-coverage">
      <summary>Azure billing sync</summary>
      <p className="method-note">Costs reported by Azure · {formatDate(scan.billing_coverage[0].from_date)} to {formatDate(scan.billing_coverage[0].through_date)}</p>
      <div className="table-scroll"><table>
        <thead><tr><th>Subscription</th><th>Latest request</th><th>Reported through</th><th>Collected costs</th></tr></thead>
        <tbody>{scan.billing_coverage.map(row => <tr key={row.subscription_id}>
          <td>{row.subscription}</td><td>{billingLabels[row.status] ?? row.status}<small>{row.queried_days} days queried</small></td>
          <td>{formatDate(row.last_reported_date)}</td>
          <td>{Object.entries(row.totals).map(([currency, amount]) => <div key={currency}>{money(Number(amount), currency)} {currency}</div>)}
            {!row.rows && '—'}</td>
        </tr>)}</tbody>
      </table></div>
    </details>}
    <label className="scan-filter">Find resource group or subscription<input type="search" value={search} onChange={event => setSearch(event.target.value)} /></label>
    {visible.length > 0 ? <div className="table-scroll"><table>
      <thead><tr><th>Resource group</th><th>{scan.period}-day forecast</th><th>Projected month end</th><th>Budget</th><th>Result</th></tr></thead>
      <tbody>{visible.map(row => <tr key={row.id}>
        <td><strong>{row.resource_group}</strong><small>{row.subscription}</small></td>
        <td>{showMoney(row.forecast, row.currency)}{row.model && <small>{row.model}{row.wape_pct !== null && ` · ${row.wape_pct}% test error`}</small>}</td>
        <td>{showMoney(row.month_end, row.currency)}{row.cost_data_through && <small>{row.cost_source} · through {formatDate(row.cost_data_through)}</small>}</td>
        <td>{showMoney(row.budget, row.currency)}{row.budget_source && <small>{row.budget_source}</small>}</td>
        <td><span className={`chip ${risky(row) ? 'warning' : ''}`}>{labels[row.status]}</span></td>
      </tr>)}</tbody>
    </table></div> : <p className="empty">{query ? 'No resource groups match your search.' : 'The scan returned no resource groups.'}</p>}
  </section>
}

export function PredictiveAnalytics({ demo }: { demo: boolean }) {
  const [period, setPeriod] = useState<Period>(30)
  const [state, setState] = useState<ScanState | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const active = state?.attempt?.status === 'queued' || state?.attempt?.status === 'running'
  const schedule = state?.schedule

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

  return <div className="stack">
    <section className="panel scan-panel" aria-labelledby="scan-azure">
      <div className="scan-command">
        <div><span className="panel-icon"><Radar size={21} aria-hidden="true" /></span><h2 id="scan-azure">Scan Azure resource groups</h2>
          <p>{demo ? 'Run forecasts on sample Azure resource groups.' : 'Check resource groups across The Zig’s Azure tenant for forecast spend and budget risks.'}</p></div>
        <div className="scan-controls">
          <label>Forecast period<select value={period} onChange={event => setPeriod(Number(event.target.value) as Period)}>
            <option value="7">Next 7 days</option><option value="30">Next 30 days</option>
          </select></label>
          <button className="button primary scan-button" disabled={active || pending} onClick={() => void scanNow()}><Radar size={18} />{active ? 'Scanning Azure…' : 'Scan now'}</button>
        </div>
      </div>
      <div className="scan-schedule">
        <Clock3 size={18} aria-hidden="true" />
        <div><strong>Automatic scans</strong><small>{schedule
          ? `Every 6 hours · ${schedule.period}-day forecast · through ${localTime(schedule.ends_at)}. The next 24 hours starts on its own.`
          : 'Starts on its own and repeats every six hours while this server is running.'}</small>
          {schedule && <small>Next scan {localTime(schedule.next_at)}</small>}</div>
      </div>
      {active && <p className="method-note" role="status">Preparing a {state?.attempt?.period}-day forecast. The last completed scan remains below.</p>}
      {(error || state?.attempt?.error) && <p className="notice error" role="alert">{error || state?.attempt?.error}</p>}
    </section>
    <ForecastAccuracy />
    <BudgetWarningReview warnings={state?.budget_warnings ?? []} onReview={updated => setState(current => current && ({
      ...current, budget_warnings: current.budget_warnings?.map(row => row.id === updated.id ? updated : row),
    }))} />
    <DeploymentWatchlist deployments={state?.deployments ?? []} summary={state?.deployment_summary} demo={demo}
      teamsConfigured={state?.teams_configured} exportIssue={state?.last_scan?.cost_export_issue}
      refresh={async () => { setState(await api<ScanState>(endpoint)) }} />
    {state?.last_scan ? <ScanResults scan={state.last_scan} /> : <p className="empty">Completed results will appear here after the first scan.</p>}
  </div>
}
