import { Search } from 'lucide-react'
import { fieldLabels, filterFields, label, type Filters, type Subscription } from './subscriptions'

export function Status({ value }: { value: string }) {
  const tone = ['active', 'confirmed', 'decided', 'renew', 'Enabled'].includes(value) ? 'good'
    : ['due', 'overdue', 'estimated', 'review_needed', 'missing', 'needs_owner', 'Suspended', 'Warning', 'Locked out'].includes(value) ? 'warning' : ''
  return <span className={`chip ${tone}`}>{label(value)}</span>
}

const unfilteredLabels = { provider: 'All vendors', owner: 'All owners', category: 'All categories', department: 'All departments', status: 'All statuses' }

export function SubscriptionSearch({ query, onChange, prompt = 'Search subscriptions' }: {
  query: string; onChange: (value: string) => void; prompt?: string
}) {
  return <label className="search-field"><Search size={16} /><input aria-label={prompt} placeholder={prompt} value={query}
    onChange={event => onChange(event.target.value)} /></label>
}

export function FilterBar({ rows, filters, setFilters, query, setQuery }: {
  rows: Subscription[]; filters: Filters; setFilters: (value: Filters) => void
  query: string; setQuery: (value: string) => void
}) {
  return <div className="filter-bar">
    <SubscriptionSearch query={query} onChange={setQuery} />
    {filterFields.map(field => <select key={field} aria-label={fieldLabels[field]} value={filters[field] ?? ''} onChange={event => setFilters({ ...filters, [field]: event.target.value })}>
      <option value="">{unfilteredLabels[field]}</option>
      {[...new Set(rows.map(row => row[field] ?? 'Missing'))].sort().map(value => <option key={value} value={value}>{field === 'status' ? label(value) : value}</option>)}
    </select>)}
    {(query || Object.values(filters).some(Boolean)) && <button className="text-button" onClick={() => { setQuery(''); setFilters({}) }}>Clear</button>}
  </div>
}
