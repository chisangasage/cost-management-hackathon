import { useState } from 'react'
import { ArrowUpRight, RefreshCw } from 'lucide-react'
import { DataPagination, usePaged } from '@/components/data-pagination'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { SubscriptionSearch } from '../../SubscriptionUi'
import { DataNotice, useData } from '../../WorkspaceData'
import { formatDate, money } from '../../subscriptions'
import { DailyTrend } from '../costs/OverviewSpendCharts'

type ResourceCost = {
  id: string; resource_id: string | null; name: string; resource_group: string | null
  subscription_id: string | null; subscription: string | null; service: string | null; resource_type: string | null
  region: string | null; total: number; last_reported_date: string; daily: Record<string, number>
  sources: ('cost_management' | 'imported')[]
}
type ResourceSpend = { from_date: string; through_date: string; currency: string; period: string; rows: ResourceCost[] }
type View = 'all' | 'resources' | 'unallocated'
type Sort = 'highest' | 'lowest' | 'name'

const periods = [
  ['month', 'Month to date'], ['last_month', 'Last month'], ['7', 'Last 7 days'],
  ['30', 'Last 30 days'], ['90', 'Last 90 days'],
] as const
const facets = [
  { key: 'subscription_id', label: 'Subscription', all: 'All subscriptions' },
  { key: 'resource_group', label: 'Resource group', all: 'All resource groups' },
  { key: 'service', label: 'Azure service', all: 'All services' },
  { key: 'region', label: 'Azure region', all: 'All regions' },
] as const
type Facet = typeof facets[number]['key']
type Filters = Partial<Record<Facet, string>>
const unavailable = '__unavailable__'
const emptyRows: ResourceCost[] = []

function matches(row: ResourceCost, filters: Filters, skip?: Facet) {
  return facets.every(({ key }) => key === skip || !filters[key] || (row[key] ?? unavailable) === filters[key])
}

function facetLabel(row: ResourceCost, field: Facet) {
  if (field === 'subscription_id') return row.subscription || row.subscription_id || 'Subscription unavailable'
  if (field === 'resource_group') return row.resource_group || 'No resource group'
  if (field === 'service') return row.service || 'Service unavailable'
  return row.region === 'global' ? 'Global' : row.region || 'Region unavailable'
}

function sourceLabel(sources: ResourceCost['sources']) {
  if (sources.length > 1) return 'Azure Cost Management and imported billing'
  return sources.includes('cost_management') ? 'Azure Cost Management' : 'Imported Azure billing'
}

function ResourceDetail({ row, data, onClose }: { row: ResourceCost; data: ResourceSpend; onClose: () => void }) {
  const resourceId = row.resource_id
  const azureLink = resourceId && /^\/subscriptions\/[a-f0-9-]{36}\/(?:resourcegroups\/[^/]+\/)?providers\//i.test(resourceId)
    ? `https://portal.azure.com/#resource${resourceId.split('/').map(encodeURIComponent).join('/')}/overview` : null
  return <Dialog open onOpenChange={open => { if (!open) onClose() }}>
    <DialogContent className="azure-spend-dialog sm:max-w-3xl">
      <DialogHeader><DialogTitle>{row.name}</DialogTitle>
        <DialogDescription>{sourceLabel(row.sources)} · {formatDate(data.from_date)} to {formatDate(data.through_date)}</DialogDescription>
      </DialogHeader>
      <dl className="detail-grid azure-cost-details">
        <div><dt>Net reported cost</dt><dd><strong>{money(row.total, data.currency)} {data.currency}</strong></dd></div>
        <div><dt>Last charge date</dt><dd>{formatDate(row.last_reported_date)}</dd></div>
        <div><dt>Subscription</dt><dd>{facetLabel(row, 'subscription_id')}</dd></div>
        <div><dt>Resource group</dt><dd>{facetLabel(row, 'resource_group')}</dd></div>
        <div><dt>Service</dt><dd>{facetLabel(row, 'service')}</dd></div>
        <div><dt>Region</dt><dd>{facetLabel(row, 'region')}</dd></div>
      </dl>
      <DailyTrend data={data} series={[row]} selected={row.name} />
      {azureLink && <a className="text-button" href={azureLink} target="_blank" rel="noreferrer">Open in Azure <ArrowUpRight size={14} /></a>}
      {resourceId && <details className="workbench-details"><summary>Azure resource ID</summary><code className="azure-resource-id">{resourceId}</code></details>}
    </DialogContent>
  </Dialog>
}

export function AzureResourceSpend({ currencies }: { currencies: string[] }) {
  const [currency, setCurrency] = useState(currencies.includes('USD') ? 'USD' : currencies[0] ?? 'USD')
  const [period, setPeriod] = useState('month')
  const [view, setView] = useState<View>('all')
  const [search, setSearch] = useState('')
  const [filters, setFilters] = useState<Filters>({})
  const [sort, setSort] = useState<Sort>('highest')
  const [detail, setDetail] = useState<string | null>(null)
  const [trend, setTrend] = useState(false)
  const parameters = new URLSearchParams({ currency, period })
  const data = useData<ResourceSpend>(`/intelligence/workspace-spend/azure-resources?${parameters}`)
  const result = data.result?.currency === currency && data.result.period === period ? data.result : null
  const rows = result?.rows ?? emptyRows
  const term = search.trim().toLowerCase()
  const searched = rows.filter(row => (view === 'all' || (view === 'resources') === Boolean(row.resource_id)) && (
    !term || [row.name, row.resource_id, row.resource_type, row.resource_group, row.subscription, row.service, row.region]
      .some(value => value?.toLowerCase().includes(term))))
  const visible = searched.filter(row => matches(row, filters))
  if (sort === 'lowest') visible.sort((a, b) => a.total - b.total)
  else if (sort === 'name') visible.sort((a, b) => a.name.localeCompare(b.name))
  const paged = usePaged(visible)
  const net = visible.reduce((sum, row) => sum + row.total, 0)
  const resourceCount = rows.filter(row => row.resource_id).length
  const matchingResources = visible.filter(row => row.resource_id).length
  const latest = visible.reduce<string | null>((day, row) => !day || row.last_reported_date > day ? row.last_reported_date : day, null)
  const selected = detail && rows.find(row => row.id === detail)
  const resetPage = () => paged.setPage(1)

  return <section className="panel azure-resource-spend">
    <div className="panel-heading azure-cost-heading">
      <div><h2>Azure resource costs</h2><p>Reported charges including credits · {currency}
        {result && result.from_date <= result.through_date && ` · ${formatDate(result.from_date)} to ${formatDate(result.through_date)}`}</p>
      </div>
      <div className="inline-actions azure-cost-actions">
        <a className="button secondary" href="#cloud/budgets">Budgets and forecasts</a>
        <a className="button secondary" href="#cloud/estimate">Estimate a deployment</a>
        <button className="button secondary" type="button" onClick={data.refresh}><RefreshCw size={15} /> Refresh data</button>
      </div>
    </div>
    <div className="cost-totals" aria-live="polite">
      <div><span>Net reported spend</span><strong>{money(visible.length ? net : null, currency)}</strong></div>
      <div><span>Resources with charges</span><strong>{result ? matchingResources.toLocaleString() : '—'}</strong></div>
      <div><span>Latest matching charge</span><strong>{formatDate(latest)}</strong></div>
    </div>
    <div className="panel-heading azure-cost-tools">
      <Tabs value={view} onValueChange={value => { setView(value as View); resetPage() }}>
        <TabsList>
          <TabsTrigger value="all">All charges {result && <span className="tab-count">{rows.length}</span>}</TabsTrigger>
          <TabsTrigger value="resources">Resources {result && <span className="tab-count">{resourceCount}</span>}</TabsTrigger>
          <TabsTrigger value="unallocated">Without resource ID {result && <span className="tab-count">{rows.length - resourceCount}</span>}</TabsTrigger>
        </TabsList>
      </Tabs>
      <div className="cost-controls azure-cost-dates">
        <label>Period <select value={period} onChange={event => { setPeriod(event.target.value); resetPage() }}>
          {periods.map(([value, title]) => <option key={value} value={value}>{title}</option>)}
        </select></label>
        <label>Currency <select value={currency} onChange={event => { setCurrency(event.target.value); resetPage() }}>
          {[...new Set([currency, ...currencies])].map(code => <option key={code}>{code}</option>)}
        </select></label>
      </div>
    </div>
    <div className="filter-bar azure-cost-filters">
      <SubscriptionSearch query={search} prompt="Search Azure resources" onChange={value => { setSearch(value); resetPage() }} />
      {facets.map(({ key, label, all }) => {
        const options = new Map<string, { label: string; count: number }>()
        const current = filters[key]
        if (current) {
          const item = rows.find(row => (row[key] ?? unavailable) === current)
          options.set(current, { label: item ? facetLabel(item, key) : 'Previously selected', count: 0 })
        }
        for (const row of searched) {
          if (!matches(row, filters, key)) continue
          const value = row[key] ?? unavailable
          const option = options.get(value)
          if (option) option.count += 1
          else options.set(value, { label: facetLabel(row, key), count: 1 })
        }
        return <select key={key} aria-label={label} value={current ?? ''} onChange={event => {
          setFilters({ ...filters, [key]: event.target.value }); resetPage()
        }}>
          <option value="">{all}</option>
          {[...options].sort(([, a], [, b]) => a.label.localeCompare(b.label)).map(([value, option]) =>
            <option key={value} value={value}>{option.label} ({option.count})</option>)}
        </select>
      })}
      <select aria-label="Sort Azure costs" value={sort} onChange={event => { setSort(event.target.value as Sort); resetPage() }}>
        <option value="highest">Highest cost first</option><option value="lowest">Lowest cost first</option><option value="name">Resource name</option>
      </select>
      {(search || Object.values(filters).some(Boolean)) && <button type="button" className="text-button"
        onClick={() => { setSearch(''); setFilters({}); resetPage() }}>Clear filters</button>}
    </div>
    {!result ? <DataNotice error={data.error} retry={data.refresh} message="Loading Azure costs…" /> :
      !visible.length ? <p className="empty" role="status">{rows.length
        ? 'No Azure charges match these filters.' : 'No Azure charges were reported for this period and currency.'}</p> : <>
        <details className="workbench-details azure-cost-trend" onToggle={event => setTrend(event.currentTarget.open)}>
          <summary>Daily spend trend</summary>
          {trend && <DailyTrend key={`${period}:${currency}`} data={result} series={visible} selected="" />}
        </details>
        <div className="table-scroll"><table>
          <thead><tr><th scope="col">Resource</th><th scope="col">Resource group</th><th scope="col">Subscription</th>
            <th scope="col">Service</th><th scope="col">Region</th><th scope="col">Net cost</th><th scope="col">Last charge</th></tr></thead>
          <tbody>{paged.pageRows.map(row => <tr key={row.id}>
            <th scope="row"><button type="button" className="text-button" onClick={() => setDetail(row.id)}>{row.name} <ArrowUpRight size={14} /></button></th>
            <td>{facetLabel(row, 'resource_group')}</td><td>{facetLabel(row, 'subscription_id')}</td>
            <td>{facetLabel(row, 'service')}</td><td>{facetLabel(row, 'region')}</td>
            <td><strong>{money(row.total, currency)}</strong></td><td>{formatDate(row.last_reported_date)}</td>
          </tr>)}</tbody>
        </table></div>
        <p className="method-note azure-cost-count" role="status">{visible.length.toLocaleString()} matching {visible.length === 1 ? 'row' : 'rows'}</p>
        <DataPagination {...paged} />
      </>}
    {selected && result && <ResourceDetail row={selected} data={result} onClose={() => setDetail(null)} />}
  </section>
}
