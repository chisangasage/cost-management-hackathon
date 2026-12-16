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
        <td><strong>{row.pricing_basis === 'usage_based' ? 'Usage-based' : money(row.billing_amount, row.currency)}</strong>
          {row.billing_amount !== null && <small>{label(row.billing_cycle)} · {label(row.cost_status)}{row.seats ? ` · ${row.seats} seats` : ''}</small>}</td>
        <td>{formatDate(row.renewal_date)}{row.renewal_status === 'overdue' && <small className="warning-text">Decision overdue</small>}</td>
        <td><Status value={row.status ?? 'missing'} /></td>
        <td>{row.flags.length ? <a className="flag-link" href={`#subscriptions/${row.id}`}>{row.flags.length} {row.flags.length === 1 ? 'flag' : 'flags'} <ArrowUpRight size={12} /></a> : <span className="muted">Clear</span>}</td>
      </tr>)}</tbody>
    </table></div>
    {!matches.length && <p className="empty">{rows.length ? 'No subscriptions match these filters.' : 'Add a subscription to start the register.'}</p>}
  </section>
}

const blank = { provider: '', name: '', owner: '', owner_subject: '', license_key: '', department: '', category: '', status: 'active', currency: 'USD', recurring_amount: '',
  billing_cycle: 'monthly', pricing_basis: 'flat', seats: '', cost_status: 'estimated', reminder_days: '30', renewal_date: '' }
export type SubscriptionDraft = Partial<typeof blank>
const templates: Record<string, SubscriptionDraft> = {
  'Microsoft 365': { provider: 'Microsoft', name: 'Microsoft 365', category: 'Productivity', pricing_basis: 'per_seat' },
  'Azure DevOps': { provider: 'Microsoft', name: 'Azure DevOps', category: 'Developer tools', pricing_basis: 'per_seat' },
  'Azure': { provider: 'Azure', name: 'Azure', category: 'Cloud infrastructure', pricing_basis: 'usage_based' },
  'OpenAI API': { provider: 'OpenAI', name: 'OpenAI API', category: 'AI services', pricing_basis: 'usage_based' },
  'Claude': { provider: 'Anthropic', name: 'Claude', category: 'AI services', pricing_basis: 'flat' },
  'Claude API': { provider: 'Anthropic', name: 'Claude API', category: 'AI services', pricing_basis: 'usage_based' },
  'Custom': { provider: '', name: '', category: '', pricing_basis: 'flat' },
}

export function SubscriptionDialog({ row, rows, draft, limited, onClose, onSaved }: {
  row: Subscription | null; rows: Subscription[]; draft?: SubscriptionDraft;
  limited: boolean;
  onClose: () => void; onSaved: (row: Subscription) => Promise<void>
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [form, setForm] = useState(() => ({ ...(row ? Object.fromEntries(Object.keys(blank).map(key =>
    [key, String(row[key as keyof Subscription] ?? '')])) as typeof blank : blank), ...draft }))
  const [template, setTemplate] = useState(draft ? 'Microsoft 365' : 'Custom')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => { dialog.current?.showModal() }, [])
  const change = (key: keyof typeof blank, value: string) => setForm(previous => ({ ...previous, [key]: value }))
  const metered = form.pricing_basis === 'usage_based'
  const duplicate = rows.some(item => item.id !== row?.id && item.provider.toLowerCase() === form.provider.trim().toLowerCase()
    && item.name.toLowerCase() === form.name.trim().toLowerCase() && !['archived', 'cancelled'].includes(item.status ?? ''))
  async function save(event: FormEvent) {
    event.preventDefault()
    setBusy(true); setError('')
    try {
      const values = { ...form, owner: form.owner || null, owner_subject: form.owner_subject || null, license_key: form.license_key || null,
        department: form.department || null, category: form.category || null,
        status: form.status || null, recurring_amount: metered ? null : form.recurring_amount || null,
        seats: form.pricing_basis === 'per_seat' ? Number(form.seats) : null,
        reminder_days: Number(form.reminder_days), renewal_date: form.renewal_date || null }
      const body = limited ? { name: values.name, provider: values.provider, category: values.category,
        reminder_days: values.reminder_days, renewal_date: values.renewal_date } : values
      const saved = await api<Subscription>(row ? `/subscriptions/${row.id}` : '/subscriptions', jsonRequest(row ? 'PUT' : 'POST', body))
      await onSaved(saved)
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  return <dialog ref={dialog} className="subscription-dialog" onCancel={event => { event.preventDefault(); if (!busy) onClose() }} aria-labelledby="subscription-form-title">
    <div className="panel-heading"><div><h2 id="subscription-form-title">{row ? 'Edit subscription' : 'Add subscription'}</h2>
      <p>{limited ? 'Update the renewal date, reminder and category for your subscription.' : metered
        ? 'The Overview shows usage charges when billing data is available.' : 'Enter the price for one billing cycle when available.'}</p></div>
      <button className="icon-button" aria-label="Close dialog" disabled={busy} onClick={onClose}><X size={20} /></button></div>
    <form onSubmit={save}>
      <div className="form-grid">
        {!row && <label className="subscription-type">Service<select aria-label="Service" value={template} onChange={event => {
          const selection = event.target.value
          setTemplate(selection)
          setForm(previous => ({ ...previous, seats: '', recurring_amount: '', ...templates[selection] }))
        }}>{Object.keys(templates).map(value => <option key={value}>{value}</option>)}</select></label>}
        {!limited && <><label>Vendor<input required maxLength={80} list="vendor-options" value={form.provider} onChange={event => change('provider', event.target.value)} /><datalist id="vendor-options">{[...new Set(['Microsoft', 'OpenAI', 'Anthropic', ...rows.map(item => item.provider)])].map(vendor => <option key={vendor} value={vendor} />)}</datalist></label>
        <label>Tool or plan<input required maxLength={160} value={form.name} onChange={event => change('name', event.target.value)} /></label>
        <label>Owner<input required={!row} maxLength={160} value={form.owner} onChange={event => change('owner', event.target.value)} /></label>
        <label>Owner’s Entra object ID<input maxLength={36} value={form.owner_subject} onChange={event => change('owner_subject', event.target.value)} /></label>
        <label>Department<input maxLength={100} value={form.department} onChange={event => change('department', event.target.value)} /></label>
        <label>License or invoice reference<input maxLength={240} value={form.license_key} onChange={event => change('license_key', event.target.value)} /></label>
        </>}
        <label>Category<input required={!row} maxLength={80} value={form.category} onChange={event => change('category', event.target.value)} /></label>
        {!limited && <>
        <label>Status<select required={!row} value={form.status} onChange={event => change('status', event.target.value)}>{row && <option value="">Missing</option>}{['active', 'inactive', 'cancelled', 'archived'].map(status => <option value={status} key={status}>{label(status)}</option>)}</select></label>
        <label>Pricing<select aria-label="Pricing" value={form.pricing_basis} onChange={event => change('pricing_basis', event.target.value)}><option value="flat">Flat fee</option><option value="per_seat">Per seat</option><option value="usage_based">Usage-based</option></select></label>
        {!metered && <label>Billing frequency<select value={form.billing_cycle} onChange={event => change('billing_cycle', event.target.value)}><option value="monthly">Monthly</option><option value="annual">Annual</option></select></label>}
        {!metered && <label>{form.pricing_basis === 'per_seat' ? 'Cost per seat' : 'Cost per cycle'}<input type="number" min="0" step="0.0001" value={form.recurring_amount} onChange={event => change('recurring_amount', event.target.value)} /></label>}
        {form.pricing_basis === 'per_seat' && <label>Seat count<input type="number" required min="1" max="1000000" step="1" value={form.seats} onChange={event => change('seats', event.target.value)} /></label>}
        <label>Currency<input required maxLength={3} pattern="[A-Za-z]{3}" value={form.currency} onChange={event => change('currency', event.target.value.toUpperCase())} /></label>
        {!metered && <label>Cost confidence<select value={form.cost_status} onChange={event => change('cost_status', event.target.value)}><option value="estimated">Estimated</option><option value="confirmed">Confirmed</option></select></label>}
        </>}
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
        {row.pricing_basis !== 'usage_based' && <><div><dt>Billing cost</dt><dd>{money(row.billing_amount, row.currency)} · {label(row.billing_cycle)}</dd></div>
          <div><dt>Cost confidence</dt><dd><Status value={row.cost_status} /></dd></div></>}
        <div><dt>Pricing</dt><dd>{row.seats ? `${row.seats} × ${money(row.recurring_amount, row.currency)}`
          : row.pricing_basis === 'usage_based' ? 'Usage-based' : 'Flat fee'}</dd></div>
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
