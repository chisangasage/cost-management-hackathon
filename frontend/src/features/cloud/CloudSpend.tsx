import { useEffect, useState } from 'react'
import { CalendarClock, Gauge, Wallet } from 'lucide-react'
import { Status } from '../../SubscriptionUi'
import { api, formatDate, money, type Meta } from '../../subscriptions'
import { DeploymentEstimate } from './DeploymentEstimate'

type CloudSummary = {
  data_available: boolean; as_of: string; month_to_date: number; latest_import_date: string | null
  by_provider: { provider: string; amount: number }[];
}
type Forecast = { estimate: number; model: string; data_stale: boolean; backtest_wape: number | null; backtest_samples: number; actual_to_date: number; forecast_variable_remaining: number; known_future_fixed: number }
type Budget = { resource_group: string; budget: number; actual_month_to_date: number; projected_month_end: number | null; budget_source: string; status: string }
type BudgetWarning = {
  id: string; subscription_id: string; subscription_name: string; resource_group: string; currency: string; budget: number;
  budget_name: string; budget_synced_on: string; model: string; holdout_wape_pct: number; cost_data_through: string | null;
  billing_provisional: boolean; reported_spend: number | null; projected_spend: number | null; overrun: number | null;
  crossing_date: string | null; reason: string | null; status: string; top_services: { service: string; cost: number }[];
}
type BudgetWarningReport = { status: string; as_of: string | null; approved_budgets?: number; rows: BudgetWarning[] }
type Recommendation = { id: string; resource: string; evidence: string; action: string }
type CloudData = {
  spend: CloudSummary; forecast: Forecast; groups: Budget[]; recommendations: Recommendation[];
  warnings: BudgetWarningReport | null; monitoredSubscription?: string;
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

export function CloudView({ meta }: { meta: Meta }) {
  const [data, setData] = useState<CloudData | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    Promise.all([
      api<CloudSummary>('/costs/summary'),
      api<Forecast>('/forecasts?provider=Azure'),
      api<{ groups: Budget[]; subscription_budget: { subscription_id: string } | null }>('/budgets/resource-groups'),
      api<Recommendation[]>('/recommendations'),
      meta.data_mode === 'live' ? api<BudgetWarningReport>('/intelligence/budget-warnings').catch(() => null) : Promise.resolve(null),
    ]).then(([spend, forecast, { groups, subscription_budget }, recommendations, warnings]) => {
      if (active) setData({ spend, forecast, groups, recommendations, warnings, monitoredSubscription: subscription_budget?.subscription_id })
    }).catch(err => { if (active) setError(err.message) })
    return () => { active = false }
  }, [meta.data_mode])
  const budgetOptions = data?.warnings?.status === 'current'
    ? data.warnings.rows.filter(row => row.projected_spend !== null && row.currency === 'USD')
      .map(row => ({ id: row.id, label: `${row.resource_group} · ${row.subscription_name}` }))
    : []
  const deploymentEstimate = <DeploymentEstimate demo={meta.data_mode === 'demo'} budgets={budgetOptions} />
  if (error) return <div className="stack"><p className="notice error" role="alert">{error}</p>{deploymentEstimate}</div>
  if (!data) return <p className="empty" role="status">Loading cloud spend…</p>
  const { spend, forecast, groups, recommendations, warnings, monitoredSubscription } = data
  if (!spend.data_available) return <div className="stack">{deploymentEstimate}<p className="empty">Import authorized usage costs to populate the cloud forecast.</p></div>
  const azure = spend.by_provider.find(row => row.provider === 'Azure')
  const assessed = new Set(warnings?.status === 'current'
    ? warnings.rows.filter(row => row.projected_spend !== null && row.subscription_id === monitoredSubscription).map(row => row.resource_group)
    : [])
  const budgetRisks = groups.filter(row => ['over_budget', 'projected_overrun'].includes(row.status) && !assessed.has(row.resource_group))
  return <div className="stack">
    {meta.data_mode === 'live' && <BudgetWarnings report={warnings} />}
    {deploymentEstimate}
    <section className="panel detail-panel">
      <div className="panel-heading"><div><h2>Azure cost forecast</h2><p>{meta.data_mode === 'live' ? 'MCPP Subscription' : 'Sample Azure account'} · Cost data through {formatDate(spend.latest_import_date)}</p></div>
        <Status value={forecast.data_stale ? 'stale feed' : 'current feed'} /></div>
      <div className="cost-totals">
        <div><span>Azure month to date</span><strong>{money(azure?.amount ?? null, 'USD')}</strong></div>
        <div><span>Projected month end</span><strong>{money(azure ? forecast.estimate : null, 'USD')}</strong></div>
        <div><span>Daily backtest error</span><strong>{forecast.backtest_wape === null ? '—' : `${forecast.backtest_wape}%`}</strong></div>
      </div>
      <p className="method-note">{forecast.model} · {forecast.backtest_samples} daily backtest samples.
        {azure && <> Projection includes {money(forecast.actual_to_date, 'USD')} reported spend, {money(forecast.forecast_variable_remaining, 'USD')} forecast usage and {money(forecast.known_future_fixed, 'USD')} known commitments.</>}
      </p>
    </section>
    {budgetRisks.length > 0 && <section className="panel"><div className="panel-heading"><div><h2>Other Azure budget estimates</h2><p>Review these resource groups using the existing workspace estimates.</p></div></div>
      <div className="table-scroll"><table><thead><tr><th>Group</th><th>Budget</th><th>Month to date</th><th>Projected</th></tr></thead>
        <tbody>{budgetRisks.map(row => <tr key={row.resource_group}><td><strong>{row.resource_group}</strong></td>
          <td>{money(row.budget, 'USD')}<small>{row.budget_source === 'Azure' ? 'Azure budget' : 'Workspace fallback'}</small></td>
          <td>{money(row.actual_month_to_date, 'USD')}</td><td>{money(row.projected_month_end, 'USD')}</td></tr>)}</tbody>
      </table></div>
    </section>}
    <section className="panel"><div className="panel-heading"><div><h2>Utilization reviews</h2><p>Resource observations that need an owner’s review.</p></div></div>
      {recommendations.map(item => <div className="history-row" key={item.id}><div><strong>{item.resource}</strong><small>{item.evidence}</small></div><span>{item.action}</span></div>)}
      {!recommendations.length && <p className="empty">No utilization review items right now.</p>}
    </section>
  </div>
}

export function Roadmap() {
  const predictions = [
    { title: 'Budget overruns', description: 'Estimate when cloud or software spend could cross a budget and show which costs are driving it.', icon: Wallet },
    { title: 'Credit and quota runway', description: 'Estimate when API credits or usage quotas could run out based on recent consumption.', icon: Gauge },
    { title: 'Renewal decisions', description: 'Compare seat usage and recurring costs before renewal so owners can review what to keep or change.', icon: CalendarClock },
  ]
  const entries = [
    ['Microsoft 365 and Azure DevOps sync', 'Import seat counts, assignments and billing evidence for licensed plans.'],
    ['OpenAI and Claude usage feeds', 'Connect organization billing and usage to compare consumption with commitments.'],
    ['Teams renewal delivery', 'Route reminders to owners with delivery history and escalation.'],
    ['ZigOS sign-in and permissions', 'Apply Finance, Admin and Owner permissions through the shared ZigOS identity platform.'],
    ['Credit runway and cost allocation', 'Connect verified credit balances and allocation tags for forecasts by team and client.'],
  ]
  return <div className="stack">
    <section className="panel predictive-roadmap" aria-labelledby="predictive-ai-title">
      <div className="panel-heading">
        <div>
          <h2 id="predictive-ai-title">Predictive AI</h2>
          <p>Give teams time to act by forecasting cost and usage risks and surfacing early warnings.</p>
        </div>
        <span className="chip warning">Coming soon</span>
      </div>
      <ul className="prediction-grid">
        {predictions.map(({ title, description, icon: Icon }) => <li key={title}>
          <span className="panel-icon"><Icon size={17} aria-hidden="true" /></span>
          <div><h3>{title}</h3><p>{description}</p></div>
        </li>)}
      </ul>
      <p className="prediction-note">Planned alerts will show the evidence behind each forecast and suggest a next step for the owner to review.</p>
    </section>
    <section className="panel roadmap" aria-label="Other planned improvements">
      {entries.map(([name, description]) => <div className="history-row" key={name}><div><strong>{name}</strong><small>{description}</small></div><span className="chip">Coming soon</span></div>)}
    </section>
  </div>
}
