import { useState } from 'react'
import { api, formatDate, jsonRequest, money } from '../../subscriptions'
import { TablePagination, useTablePages } from './TablePagination'

export type BudgetWarning = {
  id: string; resource_group: string; subscription: string; currency: string;
  month_start: string; month_end: string; first_seen: string; budget: number; budget_source: string;
  first_projection: number; latest_projection: number; model: string; cost_data_through: string;
  reviewed_at: number | null;
  outcome?: { source: string; actual_spend: number; crossed_on: string | null; lead_days: number | null };
}

function WarningOutcome({ warning }: { warning: BudgetWarning }) {
  const outcome = warning.outcome
  if (!outcome) return <>Waiting for complete billing</>
  const lead = outcome.lead_days ?? 0
  return <><strong>{outcome.crossed_on ? 'Budget reached' : 'False alert'}</strong>
    <small>{money(outcome.actual_spend, warning.currency)} at month end · {outcome.source}</small>
    {outcome.crossed_on && <small>{formatDate(outcome.crossed_on)} · {lead > 0 ? `${lead} days of lead time`
      : lead === 0 ? 'Warning on crossing date' : `Warning ${Math.abs(lead)} days after crossing`}</small>}
  </>
}

export function BudgetWarningReview({ warnings, onReview, canOperate }: { warnings: BudgetWarning[]; onReview: (row: BudgetWarning) => void; canOperate: boolean }) {
  const [filter, setFilter] = useState('all')
  const [pending, setPending] = useState<string | null>(null)
  const [error, setError] = useState('')
  const visible = filter === 'pending' ? warnings.filter(row => row.reviewed_at === null) : warnings
  const pages = useTablePages(visible)

  async function review(row: BudgetWarning) {
    setPending(row.id)
    setError('')
    try {
      const updated = await api<BudgetWarning>(`/intelligence/tenant-scans/budget-warnings/${row.id}/review`,
        jsonRequest('PUT', { decision: row.reviewed_at === null ? 'reviewed' : 'pending' }))
      onReview(updated)
    } catch (failure) {
      setError((failure as Error).message)
    } finally {
      setPending(null)
    }
  }

  return <section className="panel" aria-labelledby="budget-warning-review">
    <div className="panel-heading"><div><h2 id="budget-warning-review">Budget warning review</h2>
      <p>Review projected overruns in ZigOS. Each warning is checked against billing after the month closes.</p></div>
      <span className="chip">Review only</span>
    </div>
    {warnings.length > 0 && <div className="scan-table-tools">
      <label className="scan-filter">Show warnings<select value={filter} onChange={event => { setFilter(event.target.value); pages.reset() }}>
        <option value="all">All warnings</option><option value="pending">Needs review</option>
      </select></label>
      <TablePagination {...pages.controls} />
    </div>}
    {error && <p className="notice error" role="alert">{error}</p>}
    {visible.length ? <div className="table-scroll"><table>
      <thead><tr><th scope="col">Resource group</th><th scope="col">First warning</th><th scope="col">Latest projection</th>
        <th scope="col">Billing outcome</th><th scope="col">Review</th></tr></thead>
      <tbody>{pages.rows.map(row => <tr key={row.id}>
        <td><strong>{row.resource_group}</strong><small>{row.subscription}</small><small>Month ending {formatDate(row.month_end)}</small></td>
        <td><strong>{money(row.first_projection, row.currency)}</strong><small>{formatDate(row.first_seen)} · {row.model}</small>
          <small>Billing through {formatDate(row.cost_data_through)}</small></td>
        <td>{money(row.latest_projection, row.currency)}<small>Against {money(row.budget, row.currency)} · {row.budget_source}</small></td>
        <td><WarningOutcome warning={row} /></td>
        <td>{row.reviewed_at !== null && <small>Reviewed</small>}
          {canOperate && <button className="text-button" disabled={pending !== null} onClick={() => void review(row)}>
            {pending === row.id ? 'Saving…' : row.reviewed_at === null ? 'Mark reviewed' : 'Reopen'}
          </button>}</td>
      </tr>)}</tbody>
    </table></div> : <p className="empty">{warnings.length ? 'No warnings need review.' : 'Projected overruns will appear here after a scan finds one.'}</p>}
  </section>
}
