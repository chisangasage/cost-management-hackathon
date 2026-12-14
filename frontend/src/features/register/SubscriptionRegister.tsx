import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ArrowUpRight, CircleAlert, X } from 'lucide-react'
import { FilterBar, Status } from '../../SubscriptionUi'
import { api, filterRecords, formatDate, jsonRequest, label, money, type Filters, type Subscription } from '../../subscriptions'
import { RenewalDecision, SubscriptionHistory } from '../renewals/Renewals'

export function Register({ rows, flagged, setFlagged }: { rows: Subscription[]; flagged: boolean; setFlagged: (value: boolean) => void }) {
  const [query, setQuery] = useState('')
  const [filters, setFilters] = useState<Filters>({})
  const matches = filterRecords(rows, filters, query, flagged)
  return <section className="panel">
    <div className="panel-heading"><div><h2>Subscription register</h2><p>{matches.length} of {rows.length} subscriptions</p></div>
      <button className="button secondary" aria-pressed={flagged} onClick={() => setFlagged(!flagged)}><CircleAlert size={16} /> {flagged ? 'Showing flagged' : 'Flagged only'}</button>
    </div>
    <FilterBar rows={rows} filters={filters} setFilters={setFilters} query={query} setQuery={setQuery} />
    <div className="table-scroll"><table>
      <thead><tr><th>Subscription</th><th>Owner</th><th>Billing cost</th><th>Renewal</th><th>Status</th><th>Data quality</th></tr></thead>
      <tbody>{matches.map(row => <tr key={row.id}>
        <td><a className="row-link" href={`#subscriptions/${row.id}`}>{row.name}<ArrowUpRight size={14} /></a><small>{row.provider} · {row.category ?? 'Uncategorized'}</small></td>
        <td>{row.owner ?? 'Unassigned'}<small>{row.department}</small></td>
        <td><strong>{money(row.billing_amount, row.currency)}</strong>{row.billing_amount !== null && <small>{label(row.billing_cycle)} · {label(row.cost_status)}{row.seats ? ` · ${row.seats} seats` : ''}</small>}</td>
        <td>{formatDate(row.renewal_date)}{row.renewal_status === 'overdue' && <small className="warning-text">Decision overdue</small>}</td>
        <td><Status value={row.status ?? 'missing'} /></td>
        <td>{row.flags.length ? <a className="flag-link" href={`#subscriptions/${row.id}`}>{row.flags.length} {row.flags.length === 1 ? 'flag' : 'flags'} <ArrowUpRight size={12} /></a> : <span className="muted">Clear</span>}</td>
      </tr>)}</tbody>
    </table></div>
    {!matches.length && <p className="empty">{rows.length ? 'No subscriptions match these filters.' : 'Add a subscription to start the register.'}</p>}
  </section>
}

const blank = { provider: '', name: '', owner: '', department: '', category: '', status: 'active', currency: 'USD', recurring_amount: '',
  billing_cycle: 'monthly', pricing_basis: 'flat', seats: '', cost_status: 'estimated', reminder_days: '30', renewal_date: '' }

export function SubscriptionDialog({ row, rows, onClose, onSaved }: {
  row: Subscription | null; rows: Subscription[]; onClose: () => void; onSaved: (row: Subscription) => Promise<void>
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [form, setForm] = useState(() => row ? Object.fromEntries(Object.keys(blank).map(key => [key, String(row[key as keyof Subscription] ?? '')])) as typeof blank : blank)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => { dialog.current?.showModal() }, [])
  const change = (key: keyof typeof blank, value: string) => setForm(previous => ({ ...previous, [key]: value }))
  const duplicate = rows.some(item => item.id !== row?.id && item.provider.toLowerCase() === form.provider.trim().toLowerCase()
    && item.name.toLowerCase() === form.name.trim().toLowerCase() && !['archived', 'cancelled'].includes(item.status ?? ''))
  async function save(event: FormEvent) {
    event.preventDefault()
    setBusy(true); setError('')
    try {
      const body = { ...form, owner: form.owner || null, department: form.department || null, category: form.category || null,
        status: form.status || null, recurring_amount: form.recurring_amount || null, seats: form.pricing_basis === 'per_seat' ? Number(form.seats) : null,
        reminder_days: Number(form.reminder_days), renewal_date: form.renewal_date || null }
      const saved = await api<Subscription>(row ? `/subscriptions/${row.id}` : '/subscriptions', jsonRequest(row ? 'PUT' : 'POST', body))
      await onSaved(saved)
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  return <dialog ref={dialog} className="subscription-dialog" onCancel={event => { event.preventDefault(); if (!busy) onClose() }} aria-labelledby="subscription-form-title">
    <div className="panel-heading"><div><h2 id="subscription-form-title">{row ? 'Edit subscription' : 'Register subscription'}</h2><p>Enter the billing amount for one billing cycle.</p></div>
      <button className="icon-button" aria-label="Close dialog" disabled={busy} onClick={onClose}><X size={20} /></button></div>
    <form onSubmit={save}>
      <div className="form-grid">
        <label>Vendor<input required maxLength={80} list="vendor-options" value={form.provider} onChange={event => change('provider', event.target.value)} /><datalist id="vendor-options">{[...new Set(['Microsoft', 'OpenAI', 'Anthropic', ...rows.map(item => item.provider)])].map(vendor => <option key={vendor} value={vendor} />)}</datalist></label>
        <label>Tool or plan<input required maxLength={160} value={form.name} onChange={event => change('name', event.target.value)} /></label>
        <label>Owner<input required={!row} maxLength={160} value={form.owner} onChange={event => change('owner', event.target.value)} /></label>
        <label>Department<input maxLength={100} value={form.department} onChange={event => change('department', event.target.value)} /></label>
        <label>Category<input required={!row} maxLength={80} value={form.category} onChange={event => change('category', event.target.value)} /></label>
        <label>Status<select required={!row} value={form.status} onChange={event => change('status', event.target.value)}>{row && <option value="">Missing</option>}{['active', 'inactive', 'cancelled', 'archived'].map(status => <option value={status} key={status}>{label(status)}</option>)}</select></label>
        <label>Billing frequency<select value={form.billing_cycle} onChange={event => change('billing_cycle', event.target.value)}><option value="monthly">Monthly</option><option value="annual">Annual</option></select></label>
        <label>Pricing<select aria-label="Pricing" value={form.pricing_basis} onChange={event => change('pricing_basis', event.target.value)}><option value="flat">Flat fee</option><option value="per_seat">Per seat</option></select></label>
        <label>{form.pricing_basis === 'per_seat' ? 'Cost per seat' : 'Cost per cycle'}<input type="number" required={!row} min="0" step="0.0001" value={form.recurring_amount} onChange={event => change('recurring_amount', event.target.value)} /></label>
        {form.pricing_basis === 'per_seat' && <label>Seat count<input type="number" required min="1" max="1000000" step="1" value={form.seats} onChange={event => change('seats', event.target.value)} /></label>}
        <label>Currency<input required maxLength={3} pattern="[A-Za-z]{3}" value={form.currency} onChange={event => change('currency', event.target.value.toUpperCase())} /></label>
        <label>Cost confidence<select value={form.cost_status} onChange={event => change('cost_status', event.target.value)}><option value="estimated">Estimated</option><option value="confirmed">Confirmed</option></select></label>
        <label>Next renewal<input type="date" min="1900-01-01" value={form.renewal_date} onChange={event => change('renewal_date', event.target.value)} /></label>
        <label>Remind days before renewal<input type="number" min="1" max="365" required value={form.reminder_days} onChange={event => change('reminder_days', event.target.value)} /></label>
      </div>
      {duplicate && <p className="notice" role="status">A subscription for this vendor and tool already exists. Check the existing record before saving.</p>}
      {error && <p className="notice error" role="alert">{error}</p>}
      <div className="dialog-actions"><button className="button secondary" type="button" disabled={busy} onClick={onClose}>Cancel</button>
        <button className="button primary" disabled={busy}>{busy ? 'Saving…' : 'Save subscription'}</button></div>
    </form>
  </dialog>
}

export function SubscriptionDetails({ row, canEdit, onEdit, onSaved }: {
  row: Subscription; canEdit: boolean; onEdit: () => void; onSaved: (row: Subscription) => Promise<void>
}) {
  return <div className="stack">
    <section className="panel detail-panel">
      <div className="panel-heading"><div><h2>Billing and ownership</h2><p>{row.provider} · {row.category ?? 'Uncategorized'}</p></div>{canEdit && <button className="button secondary" onClick={onEdit}>Edit subscription</button>}</div>
      <dl className="detail-grid">
        <div><dt>Owner</dt><dd>{row.owner ?? 'Unassigned'}</dd></div><div><dt>Department</dt><dd>{row.department ?? 'Unassigned'}</dd></div>
        <div><dt>Status</dt><dd><Status value={row.status ?? 'missing'} /></dd></div>
        <div><dt>Billing cost</dt><dd>{money(row.billing_amount, row.currency)} · {label(row.billing_cycle)}</dd></div>
        <div><dt>Cost confidence</dt><dd><Status value={row.cost_status} /></dd></div>
        <div><dt>Pricing</dt><dd>{row.seats ? `${row.seats} × ${money(row.recurring_amount, row.currency)}` : 'Flat fee'}</dd></div>
        <div><dt>Next renewal</dt><dd>{formatDate(row.renewal_date)}</dd></div>
        <div><dt>Reminder</dt><dd>{row.reminder_days} days ahead · {formatDate(row.reminder_on)}</dd></div>
        <div><dt>Last reviewed</dt><dd>{formatDate(row.reviewed_at)}</dd></div>
      </dl>
      {row.flags.length > 0 && <div className="notice"><strong>Needs review</strong><ul>{row.flags.map(flag => <li key={flag}>{flag}</li>)}</ul></div>}
    </section>
    <RenewalDecision row={row} canEdit={canEdit} onSaved={onSaved} />
    <SubscriptionHistory row={row} />
  </div>
}
