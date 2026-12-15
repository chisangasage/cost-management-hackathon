import { useState } from 'react'
import { ArrowRight, Bell, CalendarClock, Download } from 'lucide-react'
import { FilterBar, Status } from '../../SubscriptionUi'
import { fieldLabels, filterRecords, formatDate, money, type Filters, type Subscription } from '../../subscriptions'

function exportSubscriptions(rows: Subscription[]) {
  const headers = ['Tool', 'Vendor', 'Owner', 'Department', 'Category', 'Status', 'Currency', 'Billing cycle',
    'Pricing basis', 'Seat count', 'Unit cost', 'Cost confidence', 'Monthly equivalent', 'Annual equivalent', 'Renewal', 'Last reviewed', 'Flags', 'Sample']
  const csvCell = (value: unknown) => {
    let content = value == null ? '' : String(value)
    if (typeof value === 'string' && /^[\s]*[=+@-]|^[\t\r\n]/.test(content)) content = "'" + content
    return '"' + content.replaceAll('"', '""') + '"'
  }
  const cells = rows.map(row => [
    row.name, row.provider, row.owner, row.department, row.category, row.status, row.currency, row.billing_cycle,
    row.pricing_basis, row.seats, row.recurring_amount, row.cost_status, row.monthly_amount?.toFixed(2),
    row.annual_amount?.toFixed(2), row.renewal_date, row.reviewed_at, row.flags.join('; '), row.synthetic ? 'Yes' : 'No',
  ])
  const csv = [headers, ...cells].map(row => row.map(csvCell).join(',')).join('\r\n')
  const url = URL.createObjectURL(new Blob(['\uFEFF', csv], { type: 'text/csv;charset=utf-8;' }))
  const link = Object.assign(document.createElement('a'), { href: url, download: 'zigos-subscription-costs.csv' })
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function CostDashboard({ rows }: { rows: Subscription[] }) {
  const [filters, setFilters] = useState<Filters>({ status: 'active' })
  const [query, setQuery] = useState('')
  const [currency, setCurrency] = useState('USD')
  const [period, setPeriod] = useState<'monthly' | 'annual'>('monthly')
  const [group, setGroup] = useState<'provider' | 'owner' | 'category' | 'department'>('provider')
  const currencies = [...new Set(['USD', ...rows.map(row => row.currency)])].sort()
  const visible = filterRecords(rows, filters, query).filter(row => row.currency === currency)
  const active = visible.filter(row => row.status === 'active')
  const total = (field: 'monthly_amount' | 'annual_amount') => active.reduce((sum, row) => sum + (row[field] ?? 0), 0)
  const groups = new Map<string, { confirmed: number; estimated: number }>()
  const amountField = period === 'annual' ? 'annual_amount' : 'monthly_amount'
  active.forEach(row => {
    const amount = row[amountField]
    if (amount === null) return
    const key = row[group] ?? 'Unassigned'
    const item = groups.get(key) ?? { confirmed: 0, estimated: 0 }
    if (row.cost_status === 'confirmed') item.confirmed += amount
    else item.estimated += amount
    groups.set(key, item)
  })
  const ordered = [...groups].sort((a, b) => (b[1].confirmed + b[1].estimated) - (a[1].confirmed + a[1].estimated))
  const max = Math.max(1, ...ordered.map(([, item]) => item.confirmed + item.estimated))
  const latest = visible.map(row => row.updated_at ?? '').sort().at(-1)
  return <section className="panel costs-panel">
    <div className="panel-heading"><div><h2>Subscription costs</h2><p>Active commitments. Updated {latest ? formatDate(latest) : '—'}.</p></div>
      <button className="button secondary" onClick={() => exportSubscriptions(visible)} disabled={!visible.length}><Download size={16} /> Export CSV</button>
    </div>
    <FilterBar rows={rows} filters={filters} setFilters={setFilters} query={query} setQuery={setQuery} />
    <div className="cost-controls">
      <label>Currency <select value={currency} onChange={event => setCurrency(event.target.value)}>{currencies.map(value => <option key={value}>{value}</option>)}</select></label>
      <label>Group by <select value={group} onChange={event => setGroup(event.target.value as typeof group)}>{(['provider', 'owner', 'category', 'department'] as const).map(value => <option value={value} key={value}>{fieldLabels[value]}</option>)}</select></label>
      <div className="segmented" aria-label="Cost period"><button aria-pressed={period === 'monthly'} onClick={() => setPeriod('monthly')}>Monthly</button><button aria-pressed={period === 'annual'} onClick={() => setPeriod('annual')}>Annual</button></div>
    </div>
    <div className="cost-totals">
      <div><span>Monthly equivalent</span><strong>{money(active.length && active.some(row => row.monthly_amount !== null) ? total('monthly_amount') : null, currency)}</strong></div>
      <div><span>Annual equivalent</span><strong>{money(active.length && active.some(row => row.annual_amount !== null) ? total('annual_amount') : null, currency)}</strong></div>
      <div><span>Active without cost</span><strong>{active.filter(row => row.billing_amount === null).length}</strong></div>
    </div>
    <div className="distribution">
      <div className="legend"><span><i /> Confirmed</span><span><i className="estimated" /> Estimated</span><span>{currency} · {visible.length} matching records · currencies shown separately</span></div>
      {ordered.map(([name, item]) => <div className="bar-row" key={name}><span>{name}</span>
        <div className="bar-track" aria-label={`${name}: ${money(item.confirmed, currency)} confirmed, ${money(item.estimated, currency)} estimated`}>
          <i style={{ width: `${item.confirmed / max * 100}%` }} /><i className="estimated" style={{ width: `${item.estimated / max * 100}%` }} />
        </div><strong>{money(item.confirmed + item.estimated, currency)}</strong>
      </div>)}
      {!ordered.length && <p className="empty">No priced active subscriptions match these filters.</p>}
    </div>
  </section>
}

export function Overview({ rows, onFlags }: { rows: Subscription[]; onFlags: () => void }) {
  const due = rows.filter(row => ['due', 'overdue'].includes(row.renewal_status))
    .sort((a, b) => (a.renewal_date ?? '').localeCompare(b.renewal_date ?? ''))
  const flagged = rows.filter(row => row.flags.length > 0)
  return <>
    <div className="overview-grid">
      <CostDashboard rows={rows} />
      <aside className="panel action-panel">
        <div className="panel-heading"><div><h2>Needs attention</h2><p>Renewals and records to review</p></div><span className="panel-icon"><Bell size={18} /></span></div>
        <div className="action-count"><div><strong>{due.length}</strong><span>Renewal decisions</span></div><div><strong>{flagged.length}</strong><span>Flagged records</span></div></div>
        {due.slice(0, 4).map(row => <a href={`#spend/subscriptions/${row.id}`} className="action-row" key={row.id}>
          <CalendarClock size={17} /><div><strong>{row.name}</strong><small>{formatDate(row.renewal_date)} · {row.owner ?? 'Needs owner'}</small></div>
          <Status value={row.renewal_status} />
        </a>)}
        {!due.length && <p className="empty">No renewal decisions due.</p>}
        <div className="action-links"><a className="text-button" href="#renewals">Open renewal queue <ArrowRight size={15} /></a>
          <button className="text-button" onClick={onFlags}>Review flagged records <ArrowRight size={15} /></button></div>
      </aside>
    </div>
  </>
}
