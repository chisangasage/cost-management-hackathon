import { useState, type FormEvent } from 'react'
import { ArrowUpRight, Sparkles } from 'lucide-react'
import { DataNotice, DataStatus, useData } from './WorkspaceData'
import { api, formatDate, jsonRequest, label, money } from './subscriptions'

type Risk = {
  id: string; kind: string; version: number; current: boolean; decision: string | null; updated_at: string;
  evidence: Record<string, unknown>;
  history: { actor: string; reason: string; decision: string; evidence_version: number; recorded_at: string }[];
}
type Brief = {
  status: 'ready' | 'evidence'; action: string; version: number;
  recommendations: { resource: number; action: string }[];
  costs: {
    currency: string; from_date: string; through_date: string; source: string; total: number; unallocated: number;
    resources: { resource_id: string; name: string; kind: string; amount: number; open_in_azure: boolean }[];
  } | null;
}
const titles: Record<string, string> = {
  azure_budget: 'Azure budget', workspace_budget: 'Workspace budget', renewal: 'Renewal', runway: 'Credit or quota',
  usage_anomaly: 'Consumption anomaly', spend_anomaly: 'Spending anomaly',
}
const outcomes: Record<string, string> = { follow_up: 'Approve follow-up', needs_review: 'Request review', dismissed: 'Dismiss' }
const evidenceLabels: Record<string, string> = {
  month_end: 'Projected month end', estimate: 'Projected month end', budget: 'Budget limit',
  crossing_date: 'Projected crossing', cost_data_through: 'Billing cutoff', model: 'Model',
  wape_pct: 'Held-out WAPE', budget_source: 'Budget source', forecast: 'Forecast',
  renewal_date: 'Renewal date', contract_seats: 'Contract seats', date: 'Observed date',
  amount: 'Observed spend', observed: 'Observed consumption', typical: 'Typical level',
  exhaustion_date: 'Projected exhaustion', remaining: 'Verified balance', unit: 'Unit',
}

function Evidence({ facts }: { facts: Record<string, unknown> }) {
  const entries = Object.entries(evidenceLabels).filter(([key]) => typeof facts[key] === 'number' || typeof facts[key] === 'string')
  return <dl className="detail-grid">
    {entries.map(([key, name]) => {
      const value = facts[key]
      const formatted = typeof value === 'number'
        ? ['month_end', 'estimate', 'budget', 'amount', 'forecast'].includes(key) && typeof facts.currency === 'string'
          ? money(value, facts.currency) : value.toLocaleString() + (key === 'wape_pct' ? '%' : '')
        : typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) ? formatDate(value) : String(value)
      return <div key={key}><dt>{name}</dt><dd>{formatted}</dd></div>
    })}
  </dl>
}

function RiskBrief({ brief, kind }: { brief: Brief; kind: string }) {
  const { costs, recommendations } = brief
  const checks = new Map(recommendations.map(item => [item.resource, item.action]))
  const costRisk = ['azure_budget', 'workspace_budget', 'spend_anomaly'].includes(kind)
  return <section className="risk-brief" aria-labelledby="review-brief-title">
    <div className="panel-heading"><div>
      <h3 id="review-brief-title">{brief.status === 'ready' ? 'AI review brief' : 'Evidence review'}</h3>
      {costs && <p>{costs.source} · {formatDate(costs.from_date)} to {formatDate(costs.through_date)} · {costs.currency}</p>}
      {brief.status === 'evidence' && <p>AI review is unavailable. {costs ? 'Reported charges and suggested checks are shown below.' : 'Use the evidence shown above.'}</p>}
    </div>{costs && <div><small>Total reported cost</small><strong>{money(costs.total, costs.currency)}</strong></div>}</div>
    {costs ? <div className="table-scroll"><table>
      <thead><tr><th scope="col">Resource</th><th scope="col">Reported cost</th><th scope="col">What to check</th></tr></thead>
      <tbody>{costs.resources.map((resource, index) => <tr key={`${resource.resource_id}-${index}`}>
        <td>{resource.open_in_azure ? <a className="row-link" target="_blank" rel="noreferrer"
          href={`https://portal.azure.com/#resource${resource.resource_id.split('/').map(encodeURIComponent).join('/')}/overview`}>
          {resource.name} <ArrowUpRight size={14} aria-hidden="true" /></a> : <strong>{resource.name}</strong>}
          {resource.kind && <small>{resource.kind}</small>}
        </td>
        <td>{money(resource.amount, costs.currency)}</td><td>{checks.get(index) ?? '—'}</td>
      </tr>)}
      {(costs.unallocated !== 0 || !costs.resources.length) && <tr><td>Charges without a resource ID</td>
        <td>{money(costs.unallocated, costs.currency)}</td><td>Group charges by service and meter to see what was billed.</td></tr>}
      </tbody>
    </table></div> : costRisk && <p className="empty">No individual charges were available for this risk’s billing period.</p>}
    <p className="method-note">{brief.action}</p>
  </section>
}

function RiskDetails({ risk, canReview, refresh }: { risk: Risk; canReview: boolean; refresh: () => void }) {
  const [decision, setDecision] = useState('follow_up')
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [loadingBrief, setLoadingBrief] = useState(false)
  const [brief, setBrief] = useState<Brief | null>(null)
  async function save(event: FormEvent) {
    event.preventDefault()
    setError(''); setBusy(true)
    try {
      await api(`/intelligence/risks/${risk.id}/decision`, jsonRequest('PUT', { decision, reason, version: risk.version }))
      refresh()
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  async function loadBrief() {
    setError(''); setLoadingBrief(true)
    try { setBrief(await api<Brief>(`/intelligence/risks/${risk.id}/brief`)) }
    catch (failure) { setError((failure as Error).message) }
    finally { setLoadingBrief(false) }
  }
  const license = risk.evidence.license as { assigned?: number; active?: number | null } | null
  return <section className="panel" aria-label="Risk evidence">
    <div className="panel-heading"><div><h2>{String(risk.evidence.title)}</h2>
      <p>{String(risk.evidence.scope)} · Evidence version {risk.version}</p></div>
      <DataStatus value={risk.current ? risk.decision ?? 'needs_review' : 'archived'} /></div>
    <Evidence facts={risk.evidence} />
    {license && <p className="method-note">{license.assigned ?? 'Unknown'} assigned seats · {license.active ?? 'Unknown'} active in 30 days</p>}
    <div className="action-links">
      {risk.kind === 'renewal' && <a className="text-button" href={`#subscriptions/${risk.evidence.subscription_id}`}>Open subscription <ArrowUpRight size={14} /></a>}
      <button className="button secondary" onClick={() => void loadBrief()} disabled={busy || loadingBrief}>
        <Sparkles size={16} aria-hidden="true" />{loadingBrief ? 'Generating AI review…' : 'Generate AI review'}</button>
    </div>
    {brief?.version === risk.version && <RiskBrief brief={brief} kind={risk.kind} />}
    {canReview && risk.current && <form className="workbench-form" onSubmit={save}>
      <label>Decision <select value={decision} onChange={event => setDecision(event.target.value)}>
        {Object.entries(outcomes).map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select></label>
      <label className="grow">Reason <input maxLength={1000} required value={reason} onChange={event => setReason(event.target.value)} /></label>
      <button className="button primary" disabled={busy || loadingBrief || !reason.trim()}>Save decision</button>
    </form>}
    {error && <div className="notice error" role="alert">{error} <button className="text-button" onClick={refresh}>Refresh evidence</button></div>}
    {risk.history.length > 0 && <details className="workbench-details"><summary>Decision history</summary>
      {[...risk.history].reverse().map((event, index) => <div className="history-row" key={index}><div>
        <strong>{outcomes[event.decision]} · {event.actor}</strong>
        <small>{formatDate(event.recorded_at)} · Evidence version {event.evidence_version}</small>
        <p>{event.reason}</p></div></div>)}</details>}
  </section>
}

export function RiskQueue({ selected, canReview }: { selected?: string; canReview: boolean }) {
  const data = useData<Risk[]>('/intelligence/risks')
  const [kind, setKind] = useState('')
  const [showHistory, setShowHistory] = useState(false)
  const visible = (data.result ?? []).filter(row => (!kind || row.kind === kind) && (showHistory || row.current))
  const detail = data.result?.find(row => row.id === selected)
  if (!data.result) return <DataNotice error={data.error} retry={data.refresh} />
  if (detail) return <div className="stack"><a className="text-button back-link" href="#predictive-analytics">Back to risk queue</a>
    <RiskDetails key={detail.id} risk={detail} canReview={canReview} refresh={data.refresh} /></div>
  return <section className="panel">
    <div className="panel-heading"><div><h2>Risk queue</h2><p>Review the evidence behind forecasts, anomalies and upcoming renewals.</p></div></div>
    <div className="cost-controls"><label>Signal <select value={kind} onChange={event => setKind(event.target.value)}><option value="">All signals</option>
      {Object.entries(titles).map(([value, text]) => <option key={value} value={value}>{text}</option>)}</select></label>
      <label className="checkbox-label"><input type="checkbox" checked={showHistory} onChange={event => setShowHistory(event.target.checked)} /> Include past risks</label>
    </div>
    {selected && <p className="notice">This risk is unavailable in your workspace.</p>}
    {visible.map(row => <a className="action-row" key={row.id} href={`#predictive-analytics/${row.id}`}><div>
      <strong>{String(row.evidence.scope)} · {titles[row.kind] ?? label(row.kind)}</strong>
      <small>{String(row.evidence.title)} · {formatDate(row.updated_at)}</small>
    </div><DataStatus value={row.current ? row.decision ?? 'needs_review' : 'archived'} /><ArrowUpRight size={16} /></a>)}
    {!visible.length && <p className="empty">No risks match this view. Live signals appear after the forecast and daily refresh jobs run.</p>}
  </section>
}

type RunwayRow = {
  id: number; name: string; provider: string; remaining: number; unit: string; balance_as_of: string; source: string;
  status: string; daily_consumption: number | null; exhaustion_date: string | null;
}

export function Runway({ canManage }: { canManage: boolean }) {
  const data = useData<RunwayRow[]>('/credits/runway')
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const values = Object.fromEntries(new FormData(form))
    setBusy(true); setMessage(''); setError('')
    try {
      await api('/credits/balance', jsonRequest('PUT', {
        ...values, usage_metric: values.usage_metric || null, resource_external_id: values.resource_external_id || null,
      }))
      form.reset()
      setMessage('Verified balance saved.')
      data.refresh()
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  return <div className="stack"><section className="panel">
    <div className="panel-heading"><div><h2>Credit and quota runway</h2><p>Review exhaustion dates estimated from verified balances and matching usage.</p></div></div>
    {!data.result ? <DataNotice error={data.error} retry={data.refresh} /> : data.result.length ? <div className="table-scroll"><table>
      <thead><tr><th scope="col">Balance</th><th scope="col">Verified remaining</th><th scope="col">Daily use</th><th scope="col">Projected exhaustion</th></tr></thead>
      <tbody>{data.result.map(row => <tr key={row.id}>
        <th scope="row">{row.name}<small>{row.provider}</small></th><td>{row.remaining.toLocaleString()} {row.unit}
          <small>{formatDate(row.balance_as_of)} · {row.source}</small></td>
        <td>{row.daily_consumption === null ? 'Unavailable' : `${row.daily_consumption.toLocaleString()} ${row.unit}`}</td>
        <td><DataStatus value={row.status} />{row.exhaustion_date && <small>{formatDate(row.exhaustion_date)}</small>}</td>
      </tr>)}</tbody></table></div> : <p className="empty">Add a verified balance to start tracking runway.</p>}
  </section>{canManage && <details className="panel workbench-details"><summary>Record a verified balance</summary>
    <form className="workbench-form" onSubmit={save}>
      <label>Provider<input name="provider" placeholder="OpenAI" required maxLength={80} /></label>
      <label>Balance name<input name="name" required maxLength={160} /></label>
      <label>Remaining<input name="remaining" type="number" min="0" step=".0001" required /></label>
      <label>Unit<input name="unit" placeholder="USD or tokens" required maxLength={40} /></label>
      <label>Verified date<input name="balance_as_of" type="date" required /></label>
      <label>Evidence reference<input name="source" required maxLength={160} /></label>
      <label>Usage metric<input name="usage_metric" placeholder="tokens for quota balances" maxLength={80} /></label>
      <label>Project or resource ID<input name="resource_external_id" maxLength={2048} /></label>
      <button className="button primary" disabled={busy}>Save balance</button>
    </form>
    {error && <p className="notice error" role="alert">{error}</p>}
    {message && <p className="notice" role="status">{message}</p>}
  </details>}</div>
}

type SpendHorizon = { horizon: string; start: string; end: string; estimate: number | null; model?: string;
  observed_days: number; minimum_days: number; available: boolean; reason?: string }
type Scenario = { incremental_total: number; currency: string; method: string }

export function ForecastPlanning({ currencies, providers, canEdit }: { currencies: string[]; providers: string[]; canEdit: boolean }) {
  const [currency, setCurrency] = useState(currencies.includes('USD') ? 'USD' : currencies[0] ?? 'USD')
  const [provider, setProvider] = useState('')
  const [scenario, setScenario] = useState<Scenario | null>(null)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const params = new URLSearchParams({ currency, ...(provider ? { provider } : {}) })
  const data = useData<{ horizons: SpendHorizon[] }>(`/forecasts/horizons?${params}`)
  async function calculate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const query = new URLSearchParams({ ...Object.fromEntries(new FormData(event.currentTarget).entries()) as Record<string, string>, currency })
    setBusy(true); setError(''); setMessage('')
    try { setScenario(await api<Scenario>(`/scenarios/client-onboarding?${query}`)) }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  async function saveBudget(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const limit = new FormData(event.currentTarget).get('monthly_limit')
    setBusy(true); setError(''); setMessage('')
    try {
      await api('/budgets', jsonRequest('POST', { name: provider || 'All providers', monthly_limit: limit, currency }))
      setMessage('Monthly budget saved. The next refresh evaluates it against projected spend.')
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  return <div className="stack">
    <section className="panel"><div className="panel-heading"><div><h2>Spending horizons</h2><p>Review the projection and history available for each period.</p></div></div>
      <div className="cost-controls"><label>Provider <select value={provider} onChange={event => setProvider(event.target.value)}>
        <option value="">All providers</option>{providers.map(name => <option key={name}>{name}</option>)}</select></label>
        <label>Currency <select value={currency} onChange={event => { setCurrency(event.target.value); setScenario(null) }}>
          {[...new Set([currency, ...currencies])].map(value => <option key={value}>{value}</option>)}</select></label></div>
      {!data.result ? <DataNotice error={data.error} retry={data.refresh} /> : <div className="table-scroll"><table>
        <thead><tr><th scope="col">Horizon</th><th scope="col">Projection</th><th scope="col">Evidence</th></tr></thead>
        <tbody>{data.result.horizons.map(row => <tr key={row.horizon}><th scope="row">{label(row.horizon)}
          <small>{formatDate(row.start)} to {formatDate(row.end)}</small></th><td>{money(row.estimate, currency)}</td>
          <td>{row.available ? row.model : row.reason}<small>{row.observed_days} observed days · {row.minimum_days} required</small></td></tr>)}</tbody>
      </table></div>}
    </section>
    {canEdit && <details className="panel workbench-details"><summary>Set a monthly spending budget</summary>
      <form className="workbench-form" onSubmit={saveBudget}><label>Limit for {provider || 'all providers'} ({currency})
        <input name="monthly_limit" type="number" min=".0001" step=".0001" required /></label>
        <button className="button primary" disabled={busy}>Save budget</button></form>
    </details>}
    <details className="panel workbench-details"><summary>Estimate a client onboarding scenario</summary>
      <form className="workbench-form" onSubmit={calculate}>
        <label>Daily usage ({currency})<input name="daily_variable" type="number" min="0" step=".01" defaultValue="0" required /></label>
        <label>Monthly fixed ({currency})<input name="monthly_fixed" type="number" min="0" step=".01" defaultValue="0" required /></label>
        <label>One-time ({currency})<input name="one_time" type="number" min="0" step=".01" defaultValue="0" required /></label>
        <label>Months<input name="months" type="number" min="1" max="12" defaultValue="6" required /></label>
        <button className="button secondary" disabled={busy}>Calculate</button>
      </form>
      {scenario && <p className="notice" role="status"><strong>{money(scenario.incremental_total, scenario.currency)}</strong> · {scenario.method}</p>}
    </details>
    {message && <p className="notice" role="status">{message}</p>}
    {error && <p className="notice error" role="alert">{error}</p>}
  </div>
}

type Delivery = { id: string; subscription_id: number; status: string; stage: string; updated_at: string;
  attempts: { status: string; at: string; message_id?: string; reason?: string }[] }

export function DeliveryHistory({ canRetry }: { canRetry: boolean }) {
  const data = useData<Delivery[]>('/renewals/delivery')
  const [error, setError] = useState('')
  async function retry(id: string) {
    setError('')
    try {
      await api(`/renewals/delivery/${id}/retry`, jsonRequest('PUT', {}))
      data.refresh()
    } catch (failure) { setError((failure as Error).message) }
  }
  return <section className="panel"><div className="panel-heading"><div><h2>Teams delivery history</h2>
    <p>Track owner and Finance reminders from queue to confirmed delivery.</p></div></div>
    {error && <p className="notice error" role="alert">{error}</p>}
    {!data.result ? <DataNotice error={data.error} retry={data.refresh} /> : !data.result.length
      ? <p className="empty">Delivery attempts will appear after the first verified Teams workflow run.</p>
      : data.result.map(row => <details className="workbench-details" key={row.id}><summary>{label(row.stage)} reminder · {formatDate(row.updated_at)} <DataStatus value={row.status} /></summary>
        <a className="text-button back-link" href={`#subscriptions/${row.subscription_id}`}>View subscription <ArrowUpRight size={14} /></a>
        {row.attempts.map((attempt, index) => <div className="history-row" key={index}><div><strong>{label(attempt.status)}</strong>
          <small>{formatDate(attempt.at)}{attempt.message_id && ` · Message ${attempt.message_id}`}</small>{attempt.reason && <p>{attempt.reason}</p>}
        </div></div>)}
        {canRetry && row.status === 'failed' && <button className="button secondary" onClick={() => void retry(row.id)}>Retry delivery</button>}
      </details>)}
  </section>
}
