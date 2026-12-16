import { useState } from 'react'
import { ArrowRight, Bell, CalendarClock, Download, RefreshCw } from 'lucide-react'
import { Status } from '../../SubscriptionUi'
import { OverviewSpendCharts } from './OverviewSpendCharts'
import { fieldLabels, formatDate, money, type MicrosoftLicenses, type SpendSource, type Subscription, type WorkspaceSpend } from '../../subscriptions'

function exportSubscriptions(rows: Subscription[]) {
  const headers = ['Tool', 'Vendor', 'Owner', 'Department', 'Category', 'Status', 'Currency', 'Billing cycle',
    'Pricing basis', 'Seat count', 'Unit cost', 'Cost confidence', 'Monthly equivalent', 'Annual equivalent', 'Renewal', 'Last reviewed', 'Flags']
  const csvCell = (value: unknown) => {
    let content = value == null ? '' : String(value)
    if (typeof value === 'string' && /^[\s]*[=+@-]|^[\t\r\n]/.test(content)) content = "'" + content
    return '"' + content.replaceAll('"', '""') + '"'
  }
  const cells = rows.map(row => [
    row.name, row.provider, row.owner, row.department, row.category, row.status, row.currency, row.billing_cycle,
    row.pricing_basis, row.seats, row.recurring_amount, row.cost_status, row.monthly_amount?.toFixed(2),
    row.annual_amount?.toFixed(2), row.renewal_date, row.reviewed_at, row.flags.join('; '),
  ])
  const csv = [headers, ...cells].map(row => row.map(csvCell).join(',')).join('\r\n')
  const url = URL.createObjectURL(new Blob(['\uFEFF', csv], { type: 'text/csv;charset=utf-8;' }))
  const link = Object.assign(document.createElement('a'), { href: url, download: 'zigos-subscription-costs.csv' })
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function CostDashboard({ rows, currency }: { rows: Subscription[]; currency: string }) {
  const [period, setPeriod] = useState<'monthly' | 'annual'>('monthly')
  const [group, setGroup] = useState<'provider' | 'owner' | 'category' | 'department'>('provider')
  const active = rows.filter(row => row.status === 'active')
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
  const latest = rows.map(row => row.updated_at ?? '').sort().at(-1)
  return <section className="panel costs-panel">
    <div className="panel-heading"><div><h2>Subscription costs</h2><p>Active commitments. Updated {latest ? formatDate(latest) : '—'}.</p></div>
      <button className="button secondary" onClick={() => exportSubscriptions(rows)} disabled={!rows.length}><Download size={16} /> Export CSV</button>
    </div>
    <div className="cost-controls">
      <label>Group by <select value={group} onChange={event => setGroup(event.target.value as typeof group)}>{(['provider', 'owner', 'category', 'department'] as const).map(value => <option value={value} key={value}>{fieldLabels[value]}</option>)}</select></label>
      <div className="segmented" aria-label="Cost period"><button aria-pressed={period === 'monthly'} onClick={() => setPeriod('monthly')}>Monthly</button><button aria-pressed={period === 'annual'} onClick={() => setPeriod('annual')}>Annual</button></div>
    </div>
    <div className="cost-totals">
      <div><span>Monthly equivalent</span><strong>{money(active.length && active.some(row => row.monthly_amount !== null) ? total('monthly_amount') : null, currency)}</strong></div>
      <div><span>Annual equivalent</span><strong>{money(active.length && active.some(row => row.annual_amount !== null) ? total('annual_amount') : null, currency)}</strong></div>
      <div><span>Active missing a price</span><strong>{active.filter(row => row.billing_amount === null && row.pricing_basis !== 'usage_based').length}</strong></div>
    </div>
    <div className="distribution">
      <div className="legend"><span><i /> Confirmed</span><span><i className="estimated" /> Estimated</span><span>{currency ? `${currency} · ` : ''}{rows.length} matching records</span></div>
      {ordered.map(([name, item]) => <div className="bar-row" key={name}><span>{name}</span>
        <div className="bar-track" aria-label={`${name}: ${money(item.confirmed, currency)} confirmed, ${money(item.estimated, currency)} estimated`}>
          <i style={{ width: `${item.confirmed / max * 100}%` }} /><i className="estimated" style={{ width: `${item.estimated / max * 100}%` }} />
        </div><strong>{money(item.confirmed + item.estimated, currency)}</strong>
      </div>)}
      {!ordered.length && <p className="empty">No priced active subscriptions match these filters.</p>}
    </div>
  </section>
}

function ReportedSpend({ spend, sources, currency, byAccount, error }: {
  spend: WorkspaceSpend | null; sources: SpendSource[]; currency: string; byAccount: boolean; error: string;
}) {
  const distribution = new Map<string, { amount: number; through: string }>()
  let observed = 0
  for (const row of sources) {
    const cost = row.costs[currency]
    if (!cost) continue
    observed += 1
    const label = byAccount ? row.subscription ?? 'Unassigned Azure charges' : row.provider
    const total = distribution.get(label)
    distribution.set(label, { amount: (total?.amount ?? 0) + Number(cost.amount),
      through: total && total.through > cost.through ? total.through : cost.through })
  }
  const order = [...distribution].sort((a, b) => b[1].amount - a[1].amount)
  const through = order.map(([, row]) => row.through).sort().at(-1) ?? null
  const total = observed ? order.reduce((sum, [, row]) => sum + row.amount, 0) : null
  return <section className="panel" aria-labelledby="overview-spend-title">
    <div className="panel-heading"><div><h2 id="overview-spend-title">Reported spend</h2>
      {spend && <p>Month to date · {formatDate(spend.month_start)} to {formatDate(spend.through)}</p>}</div></div>
    <div className="cost-totals">
      <div><span>Recorded charges</span><strong>{money(total, currency)}</strong></div>
      <div><span>Sources with cost records</span><strong>{observed}</strong></div>
      <div><span>Latest recorded costs</span><strong>{formatDate(through)}</strong></div>
    </div>
    {order.length ? <div className="table-scroll connected-table"><table>
      <thead><tr><th scope="col">{byAccount ? 'Azure subscription' : 'Vendor'}</th><th scope="col">Month to date</th><th scope="col">Reported through</th></tr></thead>
      <tbody>{order.map(([label, row]) => <tr key={label}><td><strong>{label}</strong></td>
        <td>{money(row.amount, currency)}</td><td>{formatDate(row.through)}</td></tr>)}</tbody>
    </table></div> : <p className="empty" role="status">{error || (spend ? 'No charges are recorded for this selection in the current month.' : 'Loading reported costs…')}</p>}
    {error && order.length > 0 && <p className="method-note" role="status">{error}</p>}
  </section>
}

export function Overview({ rows, spend, licenses, error, refreshing, refresh, onFlags }: {
  rows: Subscription[]; spend: WorkspaceSpend | null; licenses: MicrosoftLicenses | null; error: string;
  refreshing: boolean; refresh: () => void; onFlags: () => void;
}) {
  const [vendor, setVendor] = useState('')
  const [account, setAccount] = useState('')
  const [selectedCurrency, setSelectedCurrency] = useState('')
  const [chartRefresh, setChartRefresh] = useState(0)
  const sources = spend?.sources ?? []
  const vendors = [...new Set([...rows.map(row => row.provider), ...sources.map(row => row.provider),
    ...(licenses?.rows.length ? ['Microsoft'] : [])])].sort()
  const provider = vendors.includes(vendor) ? vendor : ''
  const providerSources = sources.filter(row => !provider || row.provider === provider)
  const accounts = provider === 'Azure' ? providerSources.filter(row => row.subscription_id) : []
  const subscription = accounts.some(row => row.subscription_id === account) ? account : ''
  const scopedSources = providerSources.filter(row => !subscription || row.subscription_id === subscription)
  const vendorRows = subscription ? [] : rows.filter(row => !provider || row.provider === provider)
  const currencies = [...new Set([...vendorRows.map(row => row.currency), ...scopedSources.flatMap(row => Object.keys(row.costs))])].sort()
  const currency = currencies.includes(selectedCurrency) ? selectedCurrency : currencies.includes('USD') ? 'USD' : currencies[0] ?? ''
  const scopedRows = vendorRows.filter(row => row.currency === currency)
  const due = scopedRows.filter(row => ['due', 'overdue'].includes(row.renewal_status))
    .sort((a, b) => (a.renewal_date ?? '').localeCompare(b.renewal_date ?? ''))
  const flagged = scopedRows.filter(row => row.flags.length > 0)
  return <div className="stack">
    <section className="panel overview-filters" aria-label="Overview filters">
      <div className="cost-controls">
        <label>Vendor<select aria-label="Vendor" value={provider} onChange={event => { setVendor(event.target.value); setAccount('') }}>
          <option value="">All vendors</option>{vendors.map(value => <option key={value}>{value}</option>)}
        </select></label>
        {accounts.length > 0 && <label>Azure subscription<select aria-label="Azure subscription" value={subscription} onChange={event => setAccount(event.target.value)}>
          <option value="">All Azure subscriptions</option>{accounts.map(row => <option key={row.subscription_id} value={row.subscription_id ?? ''}>{row.subscription}</option>)}
        </select></label>}
        <label>Currency<select aria-label="Currency" value={currency} disabled={!currencies.length} onChange={event => setSelectedCurrency(event.target.value)}>
          {currencies.length ? currencies.map(value => <option key={value}>{value}</option>) : <option value="">No currencies</option>}
        </select></label>
        <button className="button secondary" onClick={() => { refresh(); setChartRefresh(value => value + 1) }} disabled={refreshing}>
          <RefreshCw size={15} />{refreshing ? 'Refreshing…' : 'Refresh data'}</button>
      </div>
      {(!provider || provider === 'Microsoft') && !!licenses?.rows.length && <p className="method-note">
        <a href="#subscriptions" className="text-button">{licenses.rows.length} Microsoft licence plans <ArrowRight size={14} /></a>
      </p>}
    </section>
    <OverviewSpendCharts provider={provider} subscription={subscription} currency={currency || 'USD'} refreshVersion={chartRefresh} />
    <ReportedSpend spend={spend} sources={scopedSources} currency={currency} byAccount={provider === 'Azure'} error={error} />
    <div className="overview-grid">
      <CostDashboard rows={scopedRows} currency={currency} />
      <aside className="panel action-panel">
        <div className="panel-heading"><div><h2>Needs attention</h2><p>Renewals and records to review</p></div><span className="panel-icon"><Bell size={18} /></span></div>
        <div className="action-count"><div><strong>{due.length}</strong><span>Renewal decisions</span></div><div><strong>{flagged.length}</strong><span>Flagged records</span></div></div>
        {due.slice(0, 4).map(row => <a href={`#subscriptions/${row.id}`} className="action-row" key={row.id}>
          <CalendarClock size={17} /><div><strong>{row.name}</strong><small>{formatDate(row.renewal_date)} · {row.owner ?? 'Needs owner'}</small></div>
          <Status value={row.renewal_status} />
        </a>)}
        {!due.length && <p className="empty">No renewal decisions due.</p>}
        <div className="action-links"><a className="text-button" href="#renewals">Open renewal queue <ArrowRight size={15} /></a>
          <button className="text-button" onClick={onFlags} disabled={!flagged.length}>Review flagged records <ArrowRight size={15} /></button></div>
      </aside>
    </div>
  </div>
}
