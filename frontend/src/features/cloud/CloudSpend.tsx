import { useEffect, useState } from 'react'
import { Status } from '../../SubscriptionUi'
import { api, formatDate, money, type Meta } from '../../subscriptions'
import { useData } from '../../WorkspaceData'
import { AzureResourceSpend } from './AzureResourceSpend'
import { DeploymentEstimate } from './DeploymentEstimate'

type Forecast = { estimate: number; model: string; feed_date: string | null; data_stale: boolean; backtest_wape: number | null; backtest_samples: number; actual_to_date: number; forecast_variable_remaining: number; known_future_fixed: number }
type Budget = { resource_group: string; subscription_id: string; subscription: string; budget: number | null; actual_month_to_date: number; projected_month_end: number | null; budget_source: string; status: string }
type BudgetWarning = {
  id: string; subscription_id: string; subscription_name: string; resource_group: string; currency: string; budget: number;
  budget_name: string; budget_synced_on: string; model: string; holdout_wape_pct: number; cost_data_through: string | null;
  billing_provisional: boolean; reported_spend: number | null; projected_spend: number | null; overrun: number | null;
  crossing_date: string | null; reason: string | null; status: string; top_services: { service: string; cost: number }[];
}
type BudgetWarningReport = { status: string; as_of: string | null; approved_budgets?: number; rows: BudgetWarning[] }
type Recommendation = { id: string; resource: string; evidence: string; action: string }
type CloudData = {
  forecast: Forecast; groups: Budget[]; recommendations: Recommendation[];
  warnings: BudgetWarningReport | null;
}

const riskLabels: Record<string, string> = {
  budget_reached: 'Budget reached', projected_overrun: 'Projected budget crossing', near_budget: 'Near budget',
  projected_near_budget: 'Projected near budget',
  watch: 'Watch', within_budget: 'Within budget', stale_costs: 'Costs out of date',
  stale_budget: 'Budget out of date', insufficient_data: 'More data needed',
}

function BudgetWarnings({ report }: { report: BudgetWarningReport | null }) {
  return <section className="panel">
    <div className="panel-heading">
      <div><h2>Forecast-based budget warnings</h2><p>Azure budgets with a forecast that passed the 30-day accuracy check.</p></div>
      {report?.as_of && <span className="chip">{formatDate(report.as_of)}</span>}
    </div>
    {report?.status === 'stale' ? <p className="empty">This snapshot is out of date. Refresh the forecast to see current warnings.</p>
      : !report || report.status === 'not_run' ? <p className="empty">Budget forecasts haven’t been generated for this workspace yet.</p>
      : report.rows.length === 0 ? <p className="empty">No approved budgets match the forecasts that passed testing.</p>
      : <>
        <div className="table-scroll"><table>
          <thead><tr><th>Resource group</th><th>Azure budget</th><th>Reported spend</th><th>Projected month end</th><th>Warning and evidence</th></tr></thead>
          <tbody>{report.rows.map(row => <tr key={row.id}>
            <td><strong>{row.resource_group}</strong><small>{row.subscription_name}</small></td>
            <td>{money(row.budget, row.currency)}<small>{row.budget_name} · synced {formatDate(row.budget_synced_on)}</small></td>
            <td>{money(row.reported_spend, row.currency)}<small>Through {formatDate(row.cost_data_through)}{row.billing_provisional && ' · provisional'}</small></td>
            <td><strong>{money(row.projected_spend, row.currency)}</strong>
              {row.overrun !== null && row.overrun > 0 && <small>{money(row.overrun, row.currency)} over budget</small>}
              {row.status === 'projected_near_budget' && row.projected_spend !== null &&
                <small>{money(row.budget - row.projected_spend, row.currency)} left in budget</small>}
              {row.crossing_date && <small>{row.status === 'budget_reached' ? 'Reached' : 'Projected crossing'} {formatDate(row.crossing_date)}</small>}
            </td>
            <td><span className={`chip ${row.status === 'within_budget' ? 'good' : 'warning'}`}>{riskLabels[row.status] ?? row.status}</span>
              <small>{row.model} · {row.holdout_wape_pct}% error on the 30-day test</small>
              {row.reason && <small>{row.reason}</small>}
              {row.top_services.length > 0 && <small>Highest-spend service · {row.top_services[0].service} · {money(row.top_services[0].cost, row.currency)}</small>}
            </td>
          </tr>)}</tbody>
        </table></div>
        <p className="method-note">{report.rows.length} of {report.approved_budgets ?? report.rows.length} approved resource group budgets qualified for this forecast check.</p>
      </>}
  </section>
}

function AzureBudgets({ meta }: { meta: Meta }) {
  const [data, setData] = useState<CloudData | null>(null)
  const [error, setError] = useState('')
  const [currency, setCurrency] = useState(meta.currencies.includes('USD') ? 'USD' : meta.currencies[0] ?? 'USD')
  useEffect(() => {
    let active = true
    setData(null)
    setError('')
    Promise.all([
      api<Forecast>(`/forecasts?provider=Azure&currency=${currency}`),
      api<{ groups: Budget[] }>(`/budgets/resource-groups?currency=${currency}`),
      api<Recommendation[]>(`/recommendations?currency=${currency}`),
      api<BudgetWarningReport>('/intelligence/budget-warnings').catch(() => null),
    ]).then(([forecast, { groups }, recommendations, warnings]) => {
      if (active) setData({ forecast, groups, recommendations, warnings })
    }).catch(err => { if (active) setError(err.message) })
    return () => { active = false }
  }, [currency])
  const filters = <div className="panel cost-controls spend-options">
    <a className="text-button" href="#cloud">Back to Azure resource costs</a>
    <label>Billing currency<select value={currency}
      onChange={event => setCurrency(event.target.value)}>{[...new Set([currency, ...meta.currencies])].map(value => <option key={value}>{value}</option>)}</select></label>
    <a className="text-button" href="#predictive-analytics/azure">Review Azure forecasts</a></div>
  if (error) return <div className="stack">{filters}<p className="notice error" role="alert">{error}</p></div>
  if (!data) return <>{filters}<p className="empty" role="status">Loading cloud spend…</p></>
  const { forecast, groups, recommendations, warnings } = data
  const hasBilling = Boolean(forecast.feed_date)
  const assessed = new Set(warnings?.status === 'current'
    ? warnings.rows.filter(row => row.projected_spend !== null && row.currency === currency).map(row => `${row.subscription_id}:${row.resource_group}`)
    : [])
  const budgetRisks = groups.filter(row => ['over_budget', 'projected_overrun'].includes(row.status) && !assessed.has(`${row.subscription_id}:${row.resource_group}`))
  return <div className="stack">
    {filters}
    <section className="panel detail-panel">
      <div className="panel-heading"><div><h2>Azure cost forecast</h2><p>The Zig tenant · Cost data through {formatDate(forecast.feed_date)}</p></div>
        <Status value={forecast.data_stale ? 'stale feed' : 'current feed'} /></div>
      <div className="cost-totals">
        <div><span>Month to date in forecast</span><strong>{money(hasBilling ? forecast.actual_to_date : null, currency)}</strong></div>
        <div><span>Projected month end</span><strong>{money(hasBilling ? forecast.estimate : null, currency)}</strong></div>
        <div><span>Daily backtest error</span><strong>{forecast.backtest_wape === null ? '—' : `${forecast.backtest_wape}%`}</strong></div>
      </div>
      <p className="method-note">{forecast.model} · {forecast.backtest_samples} daily backtest samples.
        {hasBilling && <> Projection includes {money(forecast.actual_to_date, currency)} reported spend, {money(forecast.forecast_variable_remaining, currency)} forecast usage and {money(forecast.known_future_fixed, currency)} known commitments.</>}
      </p>
    </section>
    {budgetRisks.length > 0 && <section className="panel"><div className="panel-heading"><div><h2>Other Azure budget estimates</h2><p>Review these resource groups using the existing workspace estimates.</p></div></div>
      <div className="table-scroll"><table><thead><tr><th>Group</th><th>Budget</th><th>Month to date</th><th>Projected</th></tr></thead>
        <tbody>{budgetRisks.map(row => <tr key={`${row.subscription_id}:${row.resource_group}`}><td><strong>{row.resource_group}</strong><small>{row.subscription}</small></td>
          <td>{money(row.budget, currency)}<small>{row.budget_source === 'Azure' ? 'Azure budget' : 'Workspace fallback'}</small></td>
          <td>{money(row.actual_month_to_date, currency)}</td><td>{money(row.projected_month_end, currency)}</td></tr>)}</tbody>
      </table></div>
    </section>}
    <BudgetWarnings report={warnings} />
    <section className="panel"><div className="panel-heading"><div><h2>Utilization reviews</h2><p>Resource observations that need an owner’s review.</p></div></div>
      {recommendations.map(item => <div className="history-row" key={item.id}><div><strong>{item.resource}</strong><small>{item.evidence}</small></div><span>{item.action}</span></div>)}
      {!recommendations.length && <p className="empty">No utilization review items right now.</p>}
    </section>
  </div>
}

function AzureEstimator() {
  const { result, error } = useData<BudgetWarningReport>('/intelligence/budget-warnings')
  const budgets = result?.status === 'current'
    ? result.rows.filter(row => row.projected_spend !== null && row.currency === 'USD')
      .map(row => ({ id: row.id, label: `${row.resource_group} · ${row.subscription_name}` }))
    : []
  return <div className="stack">
    <div className="action-links"><a className="text-button" href="#cloud">Back to Azure resource costs</a></div>
    {error && <p className="notice warning" role="status">Budget comparisons are unavailable. You can still estimate deployment costs.</p>}
    <DeploymentEstimate budgets={budgets} />
  </div>
}

export function CloudView({ meta, view }: { meta: Meta; view?: string }) {
  if (view === 'budgets') return <AzureBudgets meta={meta} />
  if (view === 'estimate') return <AzureEstimator />
  return <AzureResourceSpend currencies={meta.currencies} />
}
