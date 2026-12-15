import { useEffect, useState, type FormEvent } from 'react'
import { InfoTip } from '@/components/info-tip'
import { ArrowUpRight } from 'lucide-react'
import { DataPagination, usePaged } from '@/components/data-pagination'
import { RowActions, usePeople } from '@/components/row-actions'
import { SyncStatus } from '@/components/sync-status'
import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { FilterBar, Status } from '../../SubscriptionUi'
import { api, filterRecords, formatDate, jsonRequest, label, money, priceSources, type Filters, type Seat, type Subscription } from '../../subscriptions'
import { RenewalDecision, SubscriptionHistory } from '../renewals/Renewals'

type View = 'all' | 'attention' | 'archived'

/** The register for one Spend tab: tools added by hand, or plans synced from Microsoft 365. */
export function Register({ scope, rows: allRows, flagged, setFlagged, canEdit, onEdit }: {
  scope: 'manual' | 'm365'; rows: Subscription[]; flagged: boolean; setFlagged: (value: boolean) => void; canEdit: boolean; onEdit: (row: Subscription) => void
}) {
  const rows = allRows.filter(row => (row.source === 'm365') === (scope === 'm365'))
  const [query, setQuery] = useState('')
  const [filters, setFilters] = useState<Filters>({})
  const view: View = flagged ? 'attention' : 'all'
  const [tab, setTab] = useState<View>(view)
  useEffect(() => setTab(view), [view])
  const visible = rows.filter(row => tab === 'archived' ? row.status === 'archived' : row.status !== 'archived')
  const scoped = visible
  const matches = filterRecords(scoped, filters, query, tab === 'attention')
  const paged = usePaged(matches)
  const counts = { all: rows.filter(row => row.status !== 'archived').length, attention: rows.filter(row => row.status !== 'archived' && row.flags.length).length,
    archived: rows.filter(row => row.status === 'archived').length }
  return <section className="panel">
    <div className="panel-heading items-center">
      <Tabs value={tab} onValueChange={value => { setTab(value as View); setFlagged(value === 'attention') }}>
        <TabsList>
          <TabsTrigger value="all">All <span className="tab-count">{counts.all}</span></TabsTrigger>
          <TabsTrigger value="attention">Needs attention <span className="tab-count">{counts.attention}</span></TabsTrigger>
          {counts.archived > 0 && <TabsTrigger value="archived">Archived <span className="tab-count">{counts.archived}</span></TabsTrigger>}
        </TabsList>
      </Tabs>
      {scope === 'm365' && <SyncStatus />}
    </div>
    <FilterBar rows={scoped} filters={filters} setFilters={setFilters} query={query} setQuery={setQuery} />
    <div className="table-scroll"><table>
      <thead><tr><th>Subscription</th><th>Owner</th><th>Billing cost<InfoTip>What each bill charges, per its billing cycle.</InfoTip></th><th>Renewal</th><th>Status</th><th>Flags<InfoTip>Things to check: missing details, an overdue review, unused or disabled seats, or a plan Microsoft has suspended.</InfoTip></th><th className="w-10"><span className="sr-only">Actions</span></th></tr></thead>
      <tbody>{paged.pageRows.map(row => <tr key={row.id}>
        <td><a className="row-link" href={`#spend/subscriptions/${row.id}`}>{row.name}<ArrowUpRight size={14} /></a><small>{row.provider}{row.category ? ` · ${row.category}` : ''}</small></td>
        <td>{row.owner ?? <span className="muted">Unassigned</span>}<small>{row.department}</small></td>
        <td><strong>{money(row.billing_amount, row.currency)}</strong>{row.billing_amount !== null
          ? <small>{label(row.billing_cycle)} · {row.price_source === 'list' ? 'List price' : label(row.cost_status)}{row.seats ? ` · ${row.seats_assigned ?? row.seats}/${row.seats} seats` : ''}</small>
          : <small className="warning-text">No price</small>}</td>
        <td>{formatDate(row.renewal_date)}{row.renewal_status === 'overdue' && <small className="warning-text">Decision overdue</small>}</td>
        <td><Status value={row.license_state && row.license_state !== 'Enabled' ? row.license_state : row.status ?? 'missing'} /></td>
        <td>{row.flags.length ? <a className="flag-link" href={`#spend/subscriptions/${row.id}`}>{row.flags.length} <ArrowUpRight size={12} /></a> : <span className="muted">—</span>}</td>
        <td className="text-right"><RowActions row={row} canEdit={canEdit} onEdit={onEdit} /></td>
      </tr>)}</tbody>
    </table></div>
    {!matches.length && <p className="empty">{rows.length ? 'Nothing matches.' : 'No subscriptions yet.'}</p>}
    <DataPagination {...paged} />
  </section>
}

const blank = { provider: '', name: '', owner: '', department: '', category: '', status: 'active', currency: 'USD', recurring_amount: '',
  billing_cycle: 'monthly', pricing_basis: 'flat', seats: '', cost_status: 'estimated', reminder_days: '30', renewal_date: '', start_date: '', end_date: '' }

export function SubscriptionDialog({ row, rows, onClose, onSaved }: {
  row: Subscription | null; rows: Subscription[]; onClose: () => void; onSaved: (row: Subscription) => Promise<void>
}) {
  const [form, setForm] = useState(() => row ? Object.fromEntries(Object.keys(blank).map(key => [key, String(row[key as keyof Subscription] ?? '')])) as typeof blank : blank)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const { data: people = [] } = usePeople()
  const change = (key: keyof typeof blank, value: string) => setForm(previous => ({ ...previous, [key]: value }))
  const duplicate = rows.some(item => item.id !== row?.id && item.provider.toLowerCase() === form.provider.trim().toLowerCase()
    && item.name.toLowerCase() === form.name.trim().toLowerCase() && !['archived', 'cancelled'].includes(item.status ?? ''))
  async function save(event: FormEvent) {
    event.preventDefault()
    setBusy(true); setError('')
    try {
      const body = { ...form, owner: form.owner || null, department: form.department || null, category: form.category || null,
        status: form.status || null, recurring_amount: form.recurring_amount || null, seats: form.pricing_basis === 'per_seat' ? Number(form.seats) : null,
        reminder_days: Number(form.reminder_days), renewal_date: form.renewal_date || null, start_date: form.start_date || null, end_date: form.end_date || null }
      const saved = await api<Subscription>(row ? `/subscriptions/${row.id}` : '/subscriptions', jsonRequest(row ? 'PUT' : 'POST', body))
      await onSaved(saved)
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  return <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
    <DialogContent className="subscription-dialog sm:max-w-2xl">
      <DialogHeader><DialogTitle>{row ? 'Edit subscription' : 'Add subscription'}</DialogTitle><DialogDescription>Amounts are per billing cycle.</DialogDescription></DialogHeader>
      <form onSubmit={save} className="grid gap-4">
        <div className="form-grid">
          <label>Vendor<input required maxLength={80} list="vendor-options" value={form.provider} onChange={event => change('provider', event.target.value)} /><datalist id="vendor-options">{[...new Set(['OpenAI', 'Anthropic', 'Fireflies', 'Microsoft 365', ...rows.map(item => item.provider)])].map(vendor => <option key={vendor} value={vendor} />)}</datalist></label>
          <label>Tool or plan<input required maxLength={160} value={form.name} onChange={event => change('name', event.target.value)} /></label>
          <label>Owner<input required={!row} maxLength={160} list="owner-options" value={form.owner} onChange={event => change('owner', event.target.value)} /><datalist id="owner-options">{people.map(person => <option key={person.id} value={person.display_name ?? ''}>{person.job_title}</option>)}</datalist></label>
          <label>Department<input maxLength={100} value={form.department} onChange={event => change('department', event.target.value)} /></label>
          <label>Category<input required={!row} maxLength={80} value={form.category} onChange={event => change('category', event.target.value)} /></label>
          <label>Status<select required={!row} value={form.status} onChange={event => change('status', event.target.value)}>{row && <option value="">Missing</option>}{['active', 'inactive', 'cancelled', 'archived'].map(status => <option value={status} key={status}>{label(status)}</option>)}</select></label>
          <label>Billing frequency<select value={form.billing_cycle} onChange={event => change('billing_cycle', event.target.value)}><option value="monthly">Monthly</option><option value="annual">Annual</option></select></label>
          <label>Pricing<select aria-label="Pricing" value={form.pricing_basis} onChange={event => change('pricing_basis', event.target.value)}><option value="flat">Flat fee</option><option value="per_seat">Per seat</option></select></label>
          <label>{form.pricing_basis === 'per_seat' ? 'Cost per seat' : 'Cost per cycle'}<input type="number" required={!row} min="0" step="0.0001" value={form.recurring_amount} onChange={event => change('recurring_amount', event.target.value)} /></label>
          {form.pricing_basis === 'per_seat' && <label>Seats<input type="number" required min="1" max="1000000" step="1" value={form.seats} onChange={event => change('seats', event.target.value)} /></label>}
          <label>Currency<input required maxLength={3} pattern="[A-Za-z]{3}" value={form.currency} onChange={event => change('currency', event.target.value.toUpperCase())} /></label>
          <label>Cost confidence<select value={form.cost_status} onChange={event => change('cost_status', event.target.value)}><option value="estimated">Estimated</option><option value="confirmed">Confirmed</option></select></label>
          <label>Next renewal<input type="date" min="1900-01-01" value={form.renewal_date} onChange={event => change('renewal_date', event.target.value)} /></label>
          <label>Billing started<input type="date" min="1900-01-01" value={form.start_date} onChange={event => change('start_date', event.target.value)} /></label>
          <label>Billing ended<input type="date" min={form.start_date || '1900-01-01'} value={form.end_date} onChange={event => change('end_date', event.target.value)} /></label>
          <label>Remind days before<input type="number" min="1" max="365" required value={form.reminder_days} onChange={event => change('reminder_days', event.target.value)} /></label>
        </div>
        {duplicate && <p className="notice" role="status">This vendor and plan already exist.</p>}
        {error && <p className="notice error" role="alert">{error}</p>}
        <DialogFooter><DialogClose render={<Button variant="outline" type="button" disabled={busy} />}>Cancel</DialogClose>
          <Button type="submit" disabled={busy}>{busy ? 'Saving…' : 'Save'}</Button></DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
}

export function SubscriptionDetails({ row, canEdit, onEdit, onSaved }: {
  row: Subscription; canEdit: boolean; onEdit: () => void; onSaved: (row: Subscription) => Promise<void>
}) {
  return <div className="stack">
    <section className="panel detail-panel">
      <div className="panel-heading"><div><h2>Billing and ownership</h2><p>{row.provider}{row.category ? ` · ${row.category}` : ''}</p></div>
        <RowActions row={row} canEdit={canEdit} onEdit={onEdit} /></div>
      <dl className="detail-grid">
        <div><dt>Owner</dt><dd>{row.owner ?? 'Unassigned'}</dd></div><div><dt>Department</dt><dd>{row.department ?? '—'}</dd></div>
        <div><dt>Status</dt><dd><Status value={row.status ?? 'missing'} /></dd></div>
        <div><dt>Billing cost</dt><dd>{money(row.billing_amount, row.currency)} · {label(row.billing_cycle)}</dd></div>
        <div><dt>Price</dt><dd>{priceSources[row.price_source]}</dd></div>
        <div><dt>Pricing</dt><dd>{row.seats ? `${row.seats} × ${money(row.recurring_amount, row.currency)}` : 'Flat fee'}</dd></div>
        <div><dt>Next renewal</dt><dd>{formatDate(row.renewal_date)}</dd></div>
        <div><dt>Reminder</dt><dd>{formatDate(row.reminder_on)} · {row.reminder_days} days before</dd></div>
        <div><dt>Billing period</dt><dd>{row.start_date ? `${formatDate(row.start_date)} – ${row.end_date ? formatDate(row.end_date) : 'now'}` : 'Not set'}</dd></div>
        {row.seats_assigned !== null && <div><dt>Seats in use</dt><dd>{row.seats_assigned} of {row.seats ?? 0}</dd></div>}
        {row.license_state && <div><dt>Microsoft state</dt><dd><Status value={row.license_state} /></dd></div>}
        <div><dt>Last reviewed</dt><dd>{formatDate(row.reviewed_at)}</dd></div>
      </dl>
      {row.flags.length > 0 && <div className="notice"><strong>Needs attention</strong><ul>{row.flags.map(flag => <li key={flag}>{flag}</li>)}</ul></div>}
    </section>
    <RenewalDecision row={row} canEdit={canEdit} onSaved={onSaved} />
    {row.source === 'm365' && <SeatHolders row={row} />}
    <SubscriptionHistory row={row} />
  </div>
}

function SeatHolders({ row }: { row: Subscription }) {
  const [seats, setSeats] = useState<Seat[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    let current = true
    api<Seat[]>(`/subscriptions/${row.id}/seats`).then(items => { if (current) setSeats(items) }).catch(err => { if (current) setError(err.message) })
    return () => { current = false }
  }, [row.id, row.updated_at])
  const paged = usePaged(seats)
  return <section className="panel"><div className="panel-heading"><h2>Seat holders</h2><p>{seats.length} assigned</p></div>
    {error && <p className="notice error" role="alert">{error}</p>}
    <div className="table-scroll"><table><tbody>{paged.pageRows.map(seat => <tr key={seat.user_id}>
      <td>{seat.display_name ?? seat.user_principal_name}<small>{seat.user_principal_name}</small></td>
      <td>{seat.account_enabled === false ? <span className="chip warning">Disabled account</span> : <span className="muted">Active</span>}</td>
    </tr>)}</tbody></table></div>
    {!seats.length && !error && <p className="empty">No seat holders synced.</p>}
    <DataPagination {...paged} />
  </section>
}
