import { useEffect, useRef, useState } from 'react'
import { ArrowRight, X } from 'lucide-react'
import { formatDate, money } from '../../subscriptions'
import { DeploymentVerification } from './DeploymentVerification'
import { TablePagination, useTablePages } from './TablePagination'

export type Deployment = {
  id: string; resource: string; subscription: string; resource_group: string; service: string; region: string | null;
  resource_id?: string; resource_type?: string; changed_paths?: string[];
  sku: string | null; changed_at: string; changed_on: string; change_type: string;
  estimate: {
    as_of: string; end: string; combined_30_days: number | null;
    automatic?: boolean; additional?: boolean;
    baseline: { model: string; first_30_days: number; budget_source: string | null } | null;
    quote: { first_30_days: number; budget_comparison: { status: string; combined: number; budget: number;
            budget_source?: string | null; deployment_only?: boolean } | null;
            billing_basis?: { from: string; through: string; days: number; amount: number };
            configuration?: string; usage_is_assumed?: boolean; assumptions?: string[];
            lines?: { id: string; name: string; unit: string; units_30_days: number; first_30_days: number; usage_source?: string | null }[];
            explanation?: { status: string; ai_status?: string; note?: string; source_urls?: string[] } };
  };
  evaluation?: { actual_30_days?: number; actual_month_end?: number; history_lead_days?: number | null; combined_lead_days?: number | null;
                 history_false_alert?: boolean; combined_false_alert?: boolean; reported_days?: number;
                 reported_scope?: string; reported_cost?: number; resource_actual_30_days?: number; resource_error?: number };
}
export type DeploymentSummary = { paired_windows: number; baseline_wape: number | null; combined_wape: number | null }
export type DeploymentEstimation = { threshold: number; estimated: number; pending: number }

function changeLabel(row: Deployment) {
  return row.change_type === 'Create' ? 'New resource' : 'Configuration changed'
}

function estimateSource(row: Deployment) {
  const { estimate } = row
  return estimate.quote.billing_basis ? 'Reported cost trend' : estimate.automatic ? 'Azure rates and usage' : 'Entered usage'
}

function DeploymentDetails({ row, onClose }: { row: Deployment; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const { estimate, evaluation } = row
  const { billing_basis: billing, budget_comparison: comparison, configuration, lines, assumptions, explanation } = estimate.quote

  useEffect(() => {
    const element = dialog.current
    if (!element) return
    if (!element.open) element.showModal()
    const close = () => element.close()
    window.addEventListener('hashchange', close)
    return () => window.removeEventListener('hashchange', close)
  }, [])

  return <dialog ref={dialog} className="deployment-dialog" aria-labelledby="deployment-details-title" onClose={onClose}>
    <div className="panel-heading deployment-dialog-heading"><div><h2 id="deployment-details-title">{row.resource}</h2>
      <p>{[row.service, row.region, row.sku].filter(Boolean).join(' · ')}</p></div>
      <button className="icon-button" type="button" aria-label="Close details" onClick={() => dialog.current?.close()}>
        <X size={20} aria-hidden="true" /></button></div>
    <section className="deployment-detail-section" aria-labelledby="deployment-estimate-heading">
      <h3 id="deployment-estimate-heading">Cost estimate</h3>
      <dl className="detail-grid">
        <div><dt>Estimated 30-day cost</dt><dd><strong>{money(estimate.quote.first_30_days, 'USD')} USD</strong></dd></div>
        <div><dt>Forecast dates</dt><dd>{formatDate(estimate.as_of)} to {formatDate(estimate.end)}</dd></div>
        <div><dt>Estimate source</dt><dd>{estimateSource(row)}</dd></div>
      </dl>
      {billing && <p>Azure reported {money(billing.amount, 'USD')} from {formatDate(billing.from)} to {formatDate(billing.through)}.
        {' '}The forecast divides that amount by {billing.days} reported days and multiplies by 30.</p>}
      {estimate.baseline && <p>{estimate.baseline.model} group baseline {money(estimate.baseline.first_30_days, 'USD')} · combined {money(estimate.combined_30_days, 'USD')}.</p>}
      {configuration && <p>{configuration}</p>}
      {!!lines?.length && <ul>{lines.map(line => <li key={line.id}>
        {line.name} · {line.units_30_days.toLocaleString(undefined, { maximumSignificantDigits: 6 })} × {line.unit} · {money(line.first_30_days, 'USD')}
        {line.usage_source && <small>{line.usage_source}</small>}
      </li>)}</ul>}
      {!!assumptions?.length && <ul>{assumptions.map(note => <li key={note}>{note}</li>)}</ul>}
      {explanation?.note && <p>{explanation.note}</p>}
      {explanation?.ai_status === 'access_denied' && <p>Microsoft Learn search succeeded. Azure OpenAI access was denied.</p>}
      {explanation?.status === 'unavailable' && <p>Microsoft Learn search was unavailable for this estimate.</p>}
      {!!explanation?.source_urls?.length && <ul>{explanation.source_urls.map((url, index) => <li key={url}>
        <a className="text-button" href={url} target="_blank" rel="noreferrer">Microsoft Learn source {index + 1}</a></li>)}</ul>}
    </section>
    {billing && <DeploymentVerification changeId={row.id} />}
    <section className="deployment-detail-section" aria-labelledby="deployment-resource-heading">
      <h3 id="deployment-resource-heading">Resource and detected change</h3>
      <dl className="detail-grid">
        <div><dt>Detected change</dt><dd>{changeLabel(row)} · {formatDate(row.changed_on)}</dd></div>
        {row.resource_group && <div><dt>Resource group</dt><dd>{row.resource_group}</dd></div>}
        {row.subscription && <div><dt>Azure subscription</dt><dd>{row.subscription}</dd></div>}
      </dl>
      {!!row.changed_paths?.length && <details><summary>Changed properties ({row.changed_paths.length})</summary>
        <ul>{row.changed_paths.map(path => <li key={path}><code>{path}</code></li>)}</ul>
      </details>}
      {row.resource_id && <details><summary>Azure resource ID</summary><p><code>{row.resource_id}</code></p></details>}
    </section>
    <section className="deployment-detail-section" aria-labelledby="deployment-billing-heading">
      <h3 id="deployment-billing-heading">Budget and billing</h3>
      {comparison && <><span className={`chip ${comparison.status === 'within_budget' ? 'good' : 'warning'}`}>
        {comparison.status === 'over_budget' ? 'At or over budget' : comparison.status === 'near_budget' ? 'Near budget'
          : comparison.deployment_only ? 'Group forecast unavailable' : 'Within budget'}
      </span><p>{comparison.deployment_only ? 'Deployment alone · ' : ''}{money(comparison.combined, 'USD')} projected against {money(comparison.budget, 'USD')}
        {comparison.budget_source ? ` · ${comparison.budget_source}` : ''}</p></>}
      {evaluation?.actual_30_days !== undefined && <p>Settled group spend {money(evaluation.actual_30_days, 'USD')}</p>}
      {evaluation?.reported_days !== undefined && <p>Azure reported {money(evaluation.reported_cost ?? null, 'USD')} for {evaluation.reported_days} of 30 days · {evaluation.reported_scope}</p>}
      {evaluation?.resource_actual_30_days !== undefined && <p>Settled deployment spend {money(evaluation.resource_actual_30_days, 'USD')} · forecast error {money(evaluation.resource_error ?? null, 'USD')}</p>}
      {evaluation?.actual_month_end !== undefined && <p>Settled budget month {money(evaluation.actual_month_end, 'USD')}</p>}
      {evaluation?.history_lead_days != null && <p>History-only warning · {evaluation.history_lead_days} days before crossing</p>}
      {evaluation?.combined_lead_days != null && <p>{comparison?.deployment_only ? 'Deployment warning' : 'Combined forecast warning'} · {evaluation.combined_lead_days} days before crossing</p>}
      {evaluation?.history_false_alert && <p>History-only warning · actual charges stayed within budget</p>}
      {evaluation?.combined_false_alert && <p>{comparison?.deployment_only ? 'Deployment warning' : 'Combined forecast warning'} · actual charges stayed within budget</p>}
      {estimate.baseline ? evaluation?.actual_30_days === undefined && <p>Awaiting settled charges.</p>
        : evaluation?.resource_actual_30_days === undefined && <p>Awaiting settled deployment charges.</p>}
    </section>
  </dialog>
}

export function DeploymentWatchlist({ deployments, summary, estimation, exportIssue }: {
  deployments: Deployment[]; summary?: DeploymentSummary; estimation?: DeploymentEstimation;
  exportIssue?: string | null;
}) {
  const [search, setSearch] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const threshold = estimation?.threshold ?? 50
  const flagged = deployments.filter(row => row.estimate && row.estimate.quote.first_30_days > threshold)
  const query = search.trim().toLowerCase()
  const visible = flagged.filter(row => [row.resource, row.service, row.resource_type, row.region, row.sku,
    row.resource_group, row.subscription].some(value => value?.toLowerCase().includes(query)))
  const pages = useTablePages(visible)
  const selected = flagged.find(row => row.id === selectedId)

  return <section className="panel" aria-labelledby="deployment-watchlist">
      <div className="panel-heading"><div><h2 id="deployment-watchlist">Flagged deployments</h2>
        <p>Azure resources estimated above {money(threshold, 'USD')} USD over 30 days.</p></div></div>
      {estimation && <ul className="scan-metrics">
        <li><strong>{flagged.length}</strong> flagged</li>
        <li><strong>{estimation.estimated}</strong> resources estimated</li>
        <li><strong>{estimation.pending}</strong> awaiting cost evidence</li>
      </ul>}
      {exportIssue && <p className="notice error" role="alert">{exportIssue}</p>}
      {summary && summary.paired_windows > 0 && <details className="scan-coverage"><summary>Forecast comparison</summary><ul className="scan-metrics">
        <li><strong>{summary.paired_windows}</strong> paired forecasts evaluated</li>
        <li>History-only error <strong>{summary.baseline_wape === null ? '—' : `${summary.baseline_wape}%`}</strong></li>
        <li>Combined forecast error <strong>{summary.combined_wape === null ? '—' : `${summary.combined_wape}%`}</strong></li>
      </ul></details>}
      {!!flagged.length && <div className="scan-table-tools">
        <label className="scan-filter">Find a deployment
          <input type="search" value={search} onChange={event => { setSearch(event.target.value); pages.reset() }} placeholder="Resource, type, group or subscription" />
        </label>
        <TablePagination {...pages.controls} />
      </div>}
      {!flagged.length ? <p className="empty" role="status">No resources have a 30-day estimate above {money(threshold, 'USD')} USD.</p> : !visible.length ?
        <p className="empty">No flagged deployments match your search.</p> :
        <div className="table-scroll scan-results-table"><table><thead><tr>
          <th scope="col">Resource</th><th scope="col">Detected change</th><th scope="col">30-day estimate</th><th scope="col">Details</th>
        </tr></thead><tbody>{pages.rows.map(row => (
          <tr key={row.id} className="deployment-row" onClick={event => {
            if (window.getSelection()?.type === 'Range') return
            event.currentTarget.querySelector('button')?.focus({ preventScroll: true })
            setSelectedId(row.id)
          }}>
            <td><strong>{row.resource}</strong><small>{[row.service, row.region, row.sku].filter(Boolean).join(' · ')}</small>
              <small>{[row.resource_group, row.subscription].filter(Boolean).join(' · ')}</small></td>
            <td>{changeLabel(row)}<small>{formatDate(row.changed_on)}</small></td>
            <td><strong>{money(row.estimate.quote.first_30_days, 'USD')}</strong><small>{estimateSource(row)}</small></td>
            <td><button className="text-button" type="button" aria-haspopup="dialog" aria-label={`View details for ${row.resource}`}
              onClick={event => { event.stopPropagation(); setSelectedId(row.id) }}>
              View details <ArrowRight size={14} aria-hidden="true" /></button></td>
          </tr>
        ))}</tbody></table></div>}
      {selected && <DeploymentDetails row={selected} onClose={() => setSelectedId('')} />}
    </section>
}
