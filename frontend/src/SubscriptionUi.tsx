import { Search } from 'lucide-react'
import { fieldLabels, filterFields, label, type Filters, type Subscription } from './subscriptions'

export function Status({ value }: { value: string }) {
  const tone = ['active', 'confirmed', 'decided', 'renew'].includes(value) ? 'good'
    : ['due', 'overdue', 'estimated', 'review_needed', 'missing', 'needs_owner', 'Warning', 'Suspended', 'LockedOut'].includes(value) ? 'warning' : ''
  return <span className={`chip ${tone}`}>{label(value)}</span>
}

const unfilteredLabels = { provider: 'All vendors', owner: 'All owners', category: 'All categories', department: 'All departments', status: 'All statuses' }

export function FilterBar({ rows, filters, setFilters, query, setQuery }: {
  rows: Subscription[]; filters: Filters; setFilters: (value: Filters) => void
  query: string; setQuery: (value: string) => void
}) {
  return <div className="filter-bar">
    <label className="search-field"><Search size={16} /><input aria-label="Search subscriptions" placeholder="Search subscriptions" value={query} onChange={event => setQuery(event.target.value)} /></label>
    {filterFields.map(field => <select key={field} aria-label={fieldLabels[field]} value={filters[field] ?? ''} onChange={event => setFilters({ ...filters, [field]: event.target.value })}>
      <option value="">{unfilteredLabels[field]}</option>
      {[...new Set(rows.map(row => row[field] ?? 'Missing'))].sort().map(value => <option key={value} value={value}>{field === 'status' ? label(value) : value}</option>)}
    </select>)}
    {(query || Object.values(filters).some(Boolean)) && <button className="text-button" onClick={() => { setQuery(''); setFilters({}) }}>Clear</button>}
  </div>
}
