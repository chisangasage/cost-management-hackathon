import { useEffect, useState } from 'react'
import { api, formatDate, money } from '../../subscriptions'

const methods = ['Chronos-2', '28-day mean'] as const
type Method = typeof methods[number]
type Errors = Partial<Record<Method, number | null>>
type Level = 'subscription' | 'resource_group'
type Window = {
  start: string; end: string; phase: 'selection' | 'holdout'; actual: number; forecast: Record<Method, number>;
}
type Scope = {
  id: string; level: Level; subscription: string; resource_group: string; currency: string;
  eligible_windows: number; windows: Window[]; validation_pick: Method | null; holdout_wape: Errors;
}
type WarningScore = { evaluated: number; overruns: number; early: number; late: number; missed: number; false_alerts: number }
type BillingHistory = {
  from: string; through: string; requested_days: number;
  subscriptions: { subscription_id: string; subscription: string; queried_days: number; rows: number;
    first_cost_day: string | null; last_cost_day: string | null; statuses: Record<string, number> }[];
}
type Report = {
  mode: 'demo' | 'live'; through: string; generated_at: string; window_count: number; min_history: number;
  target_wape: number; sources: string[]; scopes: Scope[];
  segments: { level: Level; currency: string; scopes: number; scored_scopes: number; holdout_wape: Errors;
    selection_wape?: number | null }[];
  budget_replay: { as_of: string | null; lead_days: number; sources: string[]; methods: Record<Method, WarningScore> };
  billing_history?: BillingHistory | null;
}

const levelNames = { subscription: 'Subscriptions', resource_group: 'Resource groups' }
const percent = (value?: number | null) => value == null ? '—' : `${value.toFixed(2)}%`
const historyStatuses: Record<string, string> = {
  collected: 'Resource costs collected', group_only: 'Group totals collected', no_cost_rows: 'No cost rows returned',
  denied: 'Access denied', unauthorized: 'Authentication failed', rate_limited: 'Rate limited',
  request_rejected: 'Request rejected', unavailable: 'Request unavailable',
}
function lowerError(errors: Errors) {
  const [chronos, baseline] = methods.map(method => errors[method])
  if (chronos == null || baseline == null) return '—'
  if (Math.abs(chronos - baseline) < 0.005) return 'Tie'
  return chronos < baseline ? methods[0] : methods[1]
}

function CostWindows({ scope }: { scope: Scope }) {
  const values = scope.windows.flatMap(window => [window.actual, ...methods.map(method => window.forecast[method])])
  const min = Math.min(0, ...values)
  const max = Math.max(0, ...values)
  const range = max - min || 1
  return <div className="accuracy-windows" aria-label="Actual and predicted 30-day costs">
    {scope.windows.map(window => <div className="accuracy-window" key={window.start}>
      <small>{window.phase === 'holdout' ? 'Holdout' : 'Model selection'}</small>
      <strong>{formatDate(window.start)} – {formatDate(window.end)}</strong>
      <dl>{(['Actual', ...methods] as const).map((name, index) => {
        const value = name === 'Actual' ? window.actual : window.forecast[name]
        return <div key={name}>
          <dt>{name}</dt><dd>{money(value, scope.currency)}</dd>
          <dd className="accuracy-track" aria-hidden="true">
            <span className={`accuracy-bar bar-${index}`} style={{
              left: `${100 * (Math.min(0, value) - min) / range}%`, width: `${100 * Math.abs(value) / range}%`,
            }} />
          </dd>
        </div>
      })}</dl>
    </div>)}
  </div>
}

function HistoricalBilling({ history }: { history: BillingHistory }) {
  return <details className="scan-coverage accuracy-extra"><summary>Azure historical billing coverage</summary>
    <p>{formatDate(history.from)} to {formatDate(history.through)} · Days queried include successful empty responses.</p>
    <div className="table-scroll"><table>
      <thead><tr><th scope="col">Subscription</th><th scope="col">Days queried</th><th scope="col">Cost rows</th>
        <th scope="col">Reported costs</th><th scope="col">Latest backfill requests</th></tr></thead>
      <tbody>{history.subscriptions.map(row => <tr key={row.subscription_id}>
        <th scope="row">{row.subscription}</th><td>{row.queried_days} of {history.requested_days}</td>
        <td>{row.rows.toLocaleString()}</td><td>{row.first_cost_day && row.last_cost_day
          ? `${formatDate(row.first_cost_day)} to ${formatDate(row.last_cost_day)}` : 'No cost rows'}</td>
        <td>{Object.entries(row.statuses).map(([status, count]) => <small key={status}>{historyStatuses[status] ?? status} · {count}</small>)}
          {!Object.keys(row.statuses).length && 'Already queried'}</td>
      </tr>)}</tbody>
    </table></div>
  </details>
}

function AccuracyReport({ report }: { report: Report }) {
  const selectable = report.scopes.filter(scope => scope.windows.length)
  const [scopeId, setScopeId] = useState(selectable.find(scope => scope.level === 'subscription')?.id ?? selectable[0]?.id ?? '')
  const scope = selectable.find(row => row.id === scopeId)
  const warnings = report.budget_replay
  return <>
    <div className="table-scroll"><table>
      <thead><tr><th scope="col">Latest 30-day holdout</th><th scope="col">Scopes scored</th>
        {methods.map(method => <th scope="col" key={method}>{method} WAPE</th>)}<th scope="col">Lower error</th>
        <th scope="col">Per-scope selection WAPE</th></tr></thead>
      <tbody>{report.segments.map(row => <tr key={`${row.level}-${row.currency}`}>
        <th scope="row">{levelNames[row.level]} <small>{row.currency}</small></th><td>{row.scored_scopes} of {row.scopes}</td>
        {methods.map(method => <td key={method}>{percent(row.holdout_wape[method])}</td>)}<td>{lowerError(row.holdout_wape)}</td>
        <td>{percent(row.selection_wape)}</td>
      </tr>)}</tbody>
    </table></div>
    <p className="method-note">Target below {report.target_wape}% WAPE. Lower is better. Only scopes with {report.min_history} consecutive input days per window and complete target costs are scored.</p>
    {report.billing_history && <HistoricalBilling history={report.billing_history} />}
    {scope && <div className="accuracy-detail">
      <label className="scan-filter accuracy-filter">Compare forecasts for<select value={scopeId} onChange={event => setScopeId(event.target.value)}>
        {(['subscription', 'resource_group'] as const).map(level => <optgroup key={level} label={levelNames[level]}>
          {selectable.filter(row => row.level === level).map(row => <option key={row.id} value={row.id}>
            {row.resource_group ? `${row.resource_group} · ` : ''}{row.subscription} · {row.currency}
          </option>)}
        </optgroup>)}
      </select></label>
      <p className="accuracy-note">{methods.map(method => `${method} ${percent(scope.holdout_wape[method])}`).join(' · ')}
        {scope.validation_pick && ` · Earlier windows favored ${scope.validation_pick}`}</p>
      <CostWindows scope={scope} />
    </div>}
    <details className="scan-coverage accuracy-extra"><summary>Scope coverage</summary>
      <div className="table-scroll"><table>
        <thead><tr><th scope="col">Scope</th><th scope="col">Currency</th><th scope="col">Complete replay windows</th></tr></thead>
        <tbody>{report.scopes.map(row => <tr key={row.id}><th scope="row">{row.resource_group || row.subscription}
          {row.resource_group && <small>{row.subscription}</small>}</th><td>{row.currency}</td>
          <td>{row.eligible_windows} of {report.window_count}</td></tr>)}</tbody>
      </table></div>
    </details>
    <div className="accuracy-replay">
      <h3>Budget warning replay</h3>
      <p>Weekly simulation using budget limits{warnings.as_of ? ` from the ${formatDate(warnings.as_of)} snapshot` : ''}.
        {warnings.sources.length > 0 && ` Limits used · ${warnings.sources.join(', ')}.`}</p>
    </div>
    {methods.some(method => warnings.methods[method].evaluated > 0) ? <div className="table-scroll"><table>
      <thead><tr><th scope="col">Model</th><th scope="col">Group-months</th><th scope="col">Overruns</th>
        <th scope="col">Warned ≥{warnings.lead_days} days ahead</th><th scope="col">Warned later</th>
        <th scope="col">Missed</th><th scope="col">False alerts</th></tr></thead>
      <tbody>{methods.map(method => {
        const score = warnings.methods[method]
        return <tr key={method}><th scope="row">{method}</th><td>{score.evaluated}</td><td>{score.overruns}</td>
          <td>{score.overruns ? `${score.early} of ${score.overruns}` : '—'}</td><td>{score.late}</td><td>{score.missed}</td>
          <td>{score.false_alerts}</td></tr>
      })}</tbody>
    </table></div> : <p className="empty">No complete budget replay periods with an available limit.</p>}
    <details className="scan-coverage accuracy-extra"><summary>How accuracy is measured</summary>
      <p>{report.sources.join(' · ')}. The replay excludes the current billing month. Forecasts only use dates before each window. Historical billing adjustments and posting delays can affect how these results compare with a live forecast.</p>
      <p>WAPE divides absolute errors on 30-day totals by absolute actual costs within one currency. It is unavailable when actual costs total zero. Subscription totals include unallocated charges. Per-scope selection picks the model using earlier windows and scores those choices on the latest window. New deployments are tracked in the deployment watchlist using their own billing windows.</p>
    </details>
  </>
}

export function ForecastAccuracy() {
  const [report, setReport] = useState<Report | null>()
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    api<{ report: Report | null }>('/intelligence/tenant-scans/accuracy', { signal: controller.signal })
      .then(result => setReport(result.report))
      .catch((failure: Error) => { if (!controller.signal.aborted) setError(failure.message) })
    return () => controller.abort()
  }, [])
  return <section className="panel accuracy-panel" aria-labelledby="forecast-accuracy">
    <div className="panel-heading"><div><h2 id="forecast-accuracy">Forecast Accuracy</h2>
      <p>{report ? `${report.mode === 'demo' ? 'Sample data' : 'Azure costs'} through ${formatDate(report.through)} · ${report.window_count} replay windows · run ${formatDate(report.generated_at.slice(0, 10))}`
        : 'Compare Chronos-2 and the 28-day spending average against historical costs.'}</p></div></div>
    {error ? <p className="notice error" role="alert">{error}</p> : report ? <AccuracyReport report={report} /> :
      <p className="empty" role="status">{report === null ? 'The first saved backtest will appear here after it runs.' : 'Loading the saved backtest…'}</p>}
  </section>
}
