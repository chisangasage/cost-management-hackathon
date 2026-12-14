import { useState } from 'react'
import { api, formatDate, money } from '../../subscriptions'
import { DeploymentEstimate } from './DeploymentEstimate'

export type Deployment = {
  id: string; resource: string; subscription: string; resource_group: string; service: string; region: string;
  sku: string | null; changed_at: string; changed_on: string; change_type: string;
  baseline: { as_of: string; model: string | null; first_30_days: number | null; cost_data_through: string | null };
  estimate?: {
    as_of: string; end: string; combined_30_days: number | null;
    automatic?: boolean; additional?: boolean;
    baseline: { model: string; first_30_days: number; budget_source: string | null } | null;
    quote: { first_30_days: number; first_30_days_precise?: number; budget_comparison: { status: string; combined: number; budget: number;
            budget_source?: string | null; deployment_only?: boolean } | null;
            configuration?: string; usage_is_assumed?: boolean; assumptions?: string[];
            lines?: { id: string; name: string; unit: string; units_30_days: number; first_30_days: number; usage_source?: string | null }[];
            explanation?: { status: string; ai_status?: string; note?: string; source_urls?: string[] } };
  };
  evaluation?: { actual_30_days?: number; actual_month_end?: number; history_lead_days?: number | null; combined_lead_days?: number | null;
                 history_false_alert?: boolean; combined_false_alert?: boolean; reported_days?: number;
                 reported_scope?: string; reported_cost?: number; resource_actual_30_days?: number; resource_error?: number };
}
export type DeploymentSummary = { paired_windows: number; baseline_wape: number | null; combined_wape: number | null }

export function DeploymentWatchlist({ deployments, summary, demo, teamsConfigured, exportIssue, refresh }: {
  deployments: Deployment[]; summary?: DeploymentSummary; demo: boolean; teamsConfigured?: boolean;
  exportIssue?: string | null; refresh: () => Promise<void>;
}) {
  const [selectedId, setSelectedId] = useState('')
  const [saved, setSaved] = useState(false)
  const [estimating, setEstimating] = useState('')
  const [estimateError, setEstimateError] = useState('')
  const selected = deployments.find(row => row.id === selectedId && !row.estimate)

  async function estimateCharges(row: Deployment) {
    setEstimating(row.id)
    setEstimateError('')
    setSaved(false)
    setSelectedId('')
    try {
      await api(`/intelligence/tenant-scans/deployments/${encodeURIComponent(row.id)}/auto-estimate`, { method: 'POST' })
      await refresh()
      setSaved(true)
    } catch (error) {
      setEstimateError(`${row.resource} · ${(error as Error).message}`)
    } finally {
      setEstimating('')
    }
  }
  return <>
    <section className="panel" aria-labelledby="deployment-watchlist">
      <div className="panel-heading"><div><h2 id="deployment-watchlist">New and changed deployments</h2>
        <p>Storage and Container Apps · 30-day estimates checked against settled Azure charges.</p></div></div>
      {saved && <p className="method-note" role="status">Deployment forecast saved.</p>}
      {estimating && <p className="method-note" role="status">Reading Azure configuration, usage, prices and Microsoft Learn.</p>}
      {estimateError && <p className="notice error" role="alert">{estimateError}</p>}
      {exportIssue && <p className="notice error" role="alert">{exportIssue}</p>}
      {summary && summary.paired_windows > 0 && <div className="cost-totals">
        <div><span>Paired forecasts evaluated</span><strong>{summary.paired_windows}</strong></div>
        <div><span>History-only error</span><strong>{summary.baseline_wape === null ? '—' : `${summary.baseline_wape}%`}</strong></div>
        <div><span>Combined forecast error</span><strong>{summary.combined_wape === null ? '—' : `${summary.combined_wape}%`}</strong></div>
      </div>}
      {!deployments.length ? <p className="empty">No Storage or Container Apps changes have been recorded by the scan.</p> :
        <div className="table-scroll"><table><thead><tr>
          <th>Deployment</th><th>Change</th><th>30-day forecast</th><th>Budget and billing</th><th>Action</th>
        </tr></thead><tbody>{deployments.map(row => {
          const estimate = row.estimate
          const amount = estimate?.quote.first_30_days === 0 && (estimate.quote.first_30_days_precise ?? 0) > 0
            ? '<$0.01' : money(estimate?.quote.first_30_days ?? null, 'USD')
          const comparison = estimate?.quote.budget_comparison
          const evaluation = row.evaluation
          return <tr key={row.id}>
            <td><strong>{row.resource}</strong><small>{row.service} · {row.region}{row.sku ? ` · ${row.sku}` : ''}</small>
              <small>{row.resource_group} · {row.subscription}</small></td>
            <td>{row.change_type === 'Create' ? 'New resource' : 'Configuration changed'}<small>{formatDate(row.changed_on)}</small></td>
            <td>{estimate ? <><strong>{amount} {estimate.additional === false ? 'estimated' : 'added'}</strong>
              {estimate.baseline && <small>{estimate.baseline.model} {money(estimate.baseline.first_30_days, 'USD')} · combined {money(estimate.combined_30_days, 'USD')}</small>}
              <small>{formatDate(estimate.as_of)} to {formatDate(estimate.end)}</small>
              {estimate.automatic && <details className="estimate-evidence"><summary>{estimate.quote.usage_is_assumed ? 'Usage assumptions and sources' : 'Usage and sources'}</summary>
                {estimate.quote.configuration && <small>{estimate.quote.configuration}</small>}
                {estimate.quote.lines?.map(line => <small key={line.id}>
                  {line.name} · {line.units_30_days.toLocaleString(undefined, { maximumSignificantDigits: 6 })} × {line.unit} · {money(line.first_30_days, 'USD')}
                  {line.usage_source && ` · ${line.usage_source}`}
                </small>)}
                {estimate.quote.assumptions?.map(note => <small key={note}>{note}</small>)}
                {estimate.quote.explanation?.note && <small>{estimate.quote.explanation.note}</small>}
                {estimate.quote.explanation?.ai_status === 'access_denied' && <small>Microsoft Learn search succeeded. Azure OpenAI access was denied.</small>}
                {estimate.quote.explanation?.status === 'unavailable' && <small>Microsoft Learn search was unavailable for this estimate.</small>}
                {estimate.quote.explanation?.source_urls?.map((url, index) => <small key={url}><a className="text-button" href={url} target="_blank" rel="noreferrer">
                  Microsoft Learn source {index + 1}</a></small>)}
                <button className="text-button estimate-evidence-collapse" type="button" onClick={event => {
                  const details = event.currentTarget.closest('details')
                  if (!details) return
                  details.open = false
                  details.querySelector('summary')?.focus()
                }}>Collapse details</button>
              </details>}</> : <span className="chip">Ready to estimate</span>}</td>
            <td>
              {comparison && <><span className={`chip ${comparison.status === 'within_budget' ? 'good' : 'warning'}`}>
                {comparison.status === 'over_budget' ? 'At or over budget' : comparison.status === 'near_budget' ? 'Near budget'
                  : comparison.deployment_only ? 'Group forecast unavailable' : 'Within budget'}
              </span><small>{comparison.deployment_only ? 'Deployment alone · ' : ''}{money(comparison.combined, 'USD')} projected against {money(comparison.budget, 'USD')}
                {comparison.budget_source ? ` · ${comparison.budget_source}` : ''}</small></>}
              {evaluation?.actual_30_days !== undefined && <small>Settled spend {money(evaluation.actual_30_days, 'USD')}</small>}
              {evaluation?.reported_days !== undefined && <small>Azure reported {money(evaluation.reported_cost ?? null, 'USD')} for {evaluation.reported_days}/30 days · {evaluation.reported_scope}</small>}
              {evaluation?.resource_actual_30_days !== undefined && <small>Settled deployment spend {money(evaluation.resource_actual_30_days, 'USD')} · forecast error {money(evaluation.resource_error ?? null, 'USD')}</small>}
              {evaluation?.actual_month_end !== undefined && <small>Settled budget month {money(evaluation.actual_month_end, 'USD')}</small>}
              {evaluation?.history_lead_days != null && <small>History-only warning · {evaluation.history_lead_days} days before crossing</small>}
              {evaluation?.combined_lead_days != null && <small>{comparison?.deployment_only ? 'Deployment warning' : 'Combined forecast warning'} · {evaluation.combined_lead_days} days before crossing</small>}
              {evaluation?.history_false_alert && <small>History-only budget flag did not materialize</small>}
              {evaluation?.combined_false_alert && <small>{comparison?.deployment_only ? 'Deployment budget flag' : 'Combined budget flag'} did not materialize</small>}
              {!(estimate ? estimate.baseline : row.baseline.first_30_days !== null) && <small>Pre-change billing baseline unavailable</small>}
              {estimate?.baseline && evaluation?.actual_30_days === undefined && <small>Awaiting settled charges</small>}
              {estimate && !estimate.baseline && evaluation?.resource_actual_30_days === undefined && <small>Awaiting settled deployment charges</small>}
            </td>
            <td>{!estimate && <><button className="text-button" type="button" disabled={Boolean(estimating)}
              aria-label={`Estimate charges for ${row.resource}`} onClick={() => void estimateCharges(row)}>
              {estimating === row.id ? 'Estimating…' : 'Estimate charges'}</button>
              <small><button className="text-button" type="button" disabled={Boolean(estimating)} aria-label={`Enter usage for ${row.resource}`} onClick={() => {
                setSelectedId(row.id)
                setEstimateError('')
                setSaved(false)
              }}>Enter usage</button></small></>}</td>
          </tr>
        })}</tbody></table></div>}
      {!demo && teamsConfigured && <p className="method-note">Teams webhook configured. Pilot warnings are available here for review.</p>}
    </section>
    {selected && <DeploymentEstimate key={selected.id} demo={demo} budgets={[]} target={selected} onSaved={async () => {
      await refresh()
      setSelectedId('')
      setSaved(true)
    }} />}
  </>
}
