import { useEffect, useState, type FormEvent } from 'react'
import { InfoTip } from '@/components/info-tip'
import { ArrowUpRight } from 'lucide-react'
import { DataPagination, usePaged } from '@/components/data-pagination'
import { RowActions, usePeople } from '@/components/row-actions'
import { SyncStatus } from '@/components/sync-status'
import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { FilterBar, Status, SubscriptionSearch } from '../../SubscriptionUi'
import { api, filterRecords, formatDate, jsonRequest, label, money, priceSources, type Filters, type Seat, type Subscription } from '../../subscriptions'
import { RenewalDecision, SubscriptionHistory } from '../renewals/Renewals'
import { filterMicrosoft365, microsoft365Facets, microsoftLicenseLabel, type Microsoft365Filters } from './microsoft365Filters'

type View = 'all' | 'attention' | 'archived'

/** The register for one Spend tab: tools added by hand, or plans synced from Microsoft 365. */
export function Register({ scope, rows: allRows, flagged, setFlagged, canEdit, onEdit }: {
  scope: 'all' | 'manual' | 'm365'; rows: Subscription[]; flagged: boolean; setFlagged: (value: boolean) => void; canEdit: boolean; onEdit: (row: Subscription) => void
}) {
  const rows = allRows.filter(row => scope === 'all' || row.source === scope)
  const isMicrosoft365 = scope === 'm365'
  const [query, setQuery] = useState('')
  const [filters, setFilters] = useState<Filters>({})
  const [licenseFilters, setLicenseFilters] = useState<Microsoft365Filters>({})
  const view: View = flagged ? 'attention' : 'all'
  const [tab, setTab] = useState<View>(view)
  useEffect(() => setTab(view), [view])
  const scoped = rows.filter(row => tab === 'archived' ? row.status === 'archived' : row.status !== 'archived')
  const eligible = tab === 'attention' ? scoped.filter(row => row.flags.length) : scoped
  const matches = isMicrosoft365 ? filterMicrosoft365(eligible, licenseFilters, query) : filterRecords(eligible, filters, query)
  const paged = usePaged(matches)
  const counts = { all: rows.filter(row => row.status !== 'archived').length, attention: rows.filter(row => row.status !== 'archived' && row.flags.length).length,
    archived: rows.filter(row => row.status === 'archived').length }
  return <section className="panel">
    <div className="panel-heading items-center">
      <Tabs value={tab} onValueChange={value => { setTab(value as View); setFlagged(value === 'attention'); paged.setPage(1) }}>
        <TabsList>
          <TabsTrigger value="all">All <span className="tab-count">{counts.all}</span></TabsTrigger>
          <TabsTrigger value="attention">Needs attention <span className="tab-count">{counts.attention}</span></TabsTrigger>
          {counts.archived > 0 && <TabsTrigger value="archived">Archived <span className="tab-count">{counts.archived}</span></TabsTrigger>}
        </TabsList>
      </Tabs>
      {isMicrosoft365 && <SyncStatus />}
    </div>
    {isMicrosoft365 ? <div className="filter-bar">
      <SubscriptionSearch query={query} prompt="Search plans or SKUs" onChange={value => { setQuery(value); paged.setPage(1) }} />
      {microsoft365Facets(eligible, licenseFilters).map(({ field, label, all, options }) =>
        <select key={field} aria-label={label} value={licenseFilters[field] ?? ''} onChange={event => {
          setLicenseFilters({ ...licenseFilters, [field]: event.target.value }); paged.setPage(1)
        }}>
          <option value="">{all}</option>
          {options.map(option => <option key={option.value} value={option.value}>{option.label} ({option.count})</option>)}
        </select>)}
      {(query || Object.values(licenseFilters).some(Boolean)) && <button type="button" className="text-button"
        onClick={() => { setQuery(''); setLicenseFilters({}); paged.setPage(1) }}>Clear filters</button>}
    </div> : <FilterBar rows={scoped} filters={filters} setFilters={setFilters} query={query} setQuery={setQuery} />}
    <div className="table-scroll"><table>
      <thead><tr><th>{isMicrosoft365 ? 'License plan' : 'Subscription'}</th><th>Owner</th><th>Billing cost<InfoTip>What each bill charges, per its billing cycle.</InfoTip></th>
        {isMicrosoft365 && <th>Seats assigned / purchased</th>}<th>Renewal</th><th>{isMicrosoft365 ? 'Microsoft status' : 'Status'}</th>
        <th>Flags<InfoTip>Things to check: missing details, an overdue review, unused or disabled seats, or a plan Microsoft has suspended.</InfoTip></th><th className="w-10"><span className="sr-only">Actions</span></th></tr></thead>
      <tbody>{paged.pageRows.map(row => <tr key={row.id}>
        <td><a className="row-link" href={`#subscriptions/${row.id}`}>{row.name}<ArrowUpRight size={14} /></a>
          {isMicrosoft365 ? <small>{row.license_key?.replace(/^microsoft365:/i, '')}</small>
            : <small>{row.provider}{row.category ? ` · ${row.category}` : ''}</small>}</td>
        <td>{row.owner ?? <span className="muted">Unassigned</span>}<small>{row.department}</small></td>
        <td><strong>{row.pricing_basis === 'usage_based' ? 'Usage-based' : money(row.billing_amount, row.currency)}</strong>{row.billing_amount !== null
          ? <small>{label(row.billing_cycle)} · {row.price_source === 'list' ? 'List price' : label(row.cost_status)}{!isMicrosoft365 && row.seats ? ` · ${row.seats_assigned ?? row.seats}/${row.seats} seats` : ''}</small>
          : row.pricing_basis !== 'usage_based' && <small className="warning-text">No price</small>}</td>
        {isMicrosoft365 && <td><strong>{row.seats_assigned ?? '—'} / {row.seats ?? '—'}</strong>
          {!!row.unassigned_seats && <small>{row.unassigned_seats} unassigned</small>}
          {row.disabled_holders > 0 && <small>{row.disabled_holders} held by disabled accounts</small>}
        </td>}
        <td>{formatDate(row.renewal_date)}{row.renewal_status === 'overdue' && <small className="warning-text">Decision overdue</small>}</td>
        <td><Status value={isMicrosoft365 ? microsoftLicenseLabel(row.license_state ?? 'unknown')
          : row.license_state && row.license_state !== 'Enabled' ? row.license_state : row.status ?? 'missing'} /></td>
        <td>{row.flags.length ? <a className="flag-link" href={`#subscriptions/${row.id}`}>{row.flags.length} <ArrowUpRight size={12} /></a> : <span className="muted">—</span>}</td>
        <td className="text-right"><RowActions row={row} canEdit={canEdit} onEdit={onEdit} /></td>
      </tr>)}</tbody>
    </table></div>
    {!matches.length && <p className="empty">{isMicrosoft365
      ? rows.length ? 'No Microsoft 365 plans match these filters.' : 'No Microsoft 365 plans have synced yet.'
      : rows.length ? 'Nothing matches.' : 'No subscriptions yet.'}</p>}
    <DataPagination {...paged} />
  </section>
}

const blank = { provider: '', name: '', owner: '', owner_subject: '', license_key: '', department: '', category: '', status: 'active', currency: 'USD', recurring_amount: '',
  billing_cycle: 'monthly', pricing_basis: 'flat', seats: '', cost_status: 'estimated', reminder_days: '30', renewal_date: '', start_date: '', end_date: '' }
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
  const [form, setForm] = useState(() => ({ ...(row ? Object.fromEntries(Object.keys(blank).map(key =>
    [key, String(row[key as keyof Subscription] ?? '')])) as typeof blank : blank), ...draft }))
  const [template, setTemplate] = useState(draft ? 'Microsoft 365' : 'Custom')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const change = (key: keyof typeof blank, value: string) => setForm(previous => ({ ...previous, [key]: value }))
  const { data: people = [] } = usePeople(!limited)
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
        reminder_days: Number(form.reminder_days), renewal_date: form.renewal_date || null,
        start_date: form.start_date || null, end_date: form.end_date || null }
      const body = limited ? { name: values.name, provider: values.provider, category: values.category,
        reminder_days: values.reminder_days, renewal_date: values.renewal_date } : values
      const saved = await api<Subscription>(row ? `/subscriptions/${row.id}` : '/subscriptions', jsonRequest(row ? 'PUT' : 'POST', body))
      await onSaved(saved)
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  return <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
    <DialogContent className="subscription-editor sm:max-w-2xl" showCloseButton={!busy}>
      <DialogHeader><DialogTitle>{row ? 'Edit subscription' : 'Add subscription'}</DialogTitle>
        <DialogDescription>{limited ? 'Update the renewal date, reminder and category.' : 'Enter the price for one billing cycle.'}</DialogDescription>
      </DialogHeader>
      <form onSubmit={save}>
      <div className="form-grid">
        {!row && <label className="subscription-type">Service<select aria-label="Service" value={template} onChange={event => {
          const selection = event.target.value
          setTemplate(selection)
          setForm(previous => ({ ...previous, seats: '', recurring_amount: '', ...templates[selection] }))
        }}>{Object.keys(templates).map(value => <option key={value}>{value}</option>)}</select></label>}
        {!limited && <><label>Vendor<input required maxLength={80} list="vendor-options" value={form.provider} onChange={event => change('provider', event.target.value)} /><datalist id="vendor-options">{[...new Set(['Microsoft', 'OpenAI', 'Anthropic', ...rows.map(item => item.provider)])].map(vendor => <option key={vendor} value={vendor} />)}</datalist></label>
        <label>Tool or plan<input required maxLength={160} value={form.name} onChange={event => change('name', event.target.value)} /></label>
        <label>Owner<input required={!row} maxLength={160} value={form.owner} list="owner-options" onChange={event => {
          const name = event.target.value
          const matches = people.filter(person => (person.display_name ?? person.email) === name)
          setForm(previous => ({ ...previous, owner: name, owner_subject: matches.length === 1 ? matches[0].id : '' }))
        }} /><datalist id="owner-options">{people.map(person => <option key={person.id} value={person.display_name ?? person.email ?? ''}>{person.job_title}</option>)}</datalist></label>
        <label>Owner’s Entra object ID<input maxLength={36} value={form.owner_subject} onChange={event => change('owner_subject', event.target.value)} /></label>
        <label>Department<input maxLength={100} value={form.department} onChange={event => change('department', event.target.value)} /></label>
        <label>License or invoice reference<input maxLength={240} value={form.license_key} onChange={event => change('license_key', event.target.value)} /></label>
        </>}
        {!limited && !metered && <>
          <label>Billing started<input type="date" min="1900-01-01" value={form.start_date} onChange={event => change('start_date', event.target.value)} /></label>
          <label>Billing ended<input type="date" min={form.start_date || '1900-01-01'} value={form.end_date} onChange={event => change('end_date', event.target.value)} /></label>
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
      <DialogFooter><DialogClose render={<Button variant="outline" type="button" disabled={busy} />}>Cancel</DialogClose>
        <Button type="submit" disabled={busy}>{busy ? 'Saving' : 'Save'}</Button>
      </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
}

export function SubscriptionDetails({ row, canEdit, canManage, showHolders, onEdit, onSaved }: {
  row: Subscription; canEdit: boolean; canManage: boolean; showHolders: boolean; onEdit: () => void; onSaved: (row: Subscription) => Promise<void>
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
    <RenewalDecision row={row} canEdit={canManage} onSaved={onSaved} />
    {row.source === 'm365' && showHolders && <SeatHolders row={row} />}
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
