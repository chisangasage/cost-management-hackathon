export type Subscription = {
  id: number; provider: string; name: string; owner: string | null; department: string | null;
  category: string | null; status: string | null; renewal_date: string | null; currency: string;
  recurring_amount: number | null; billing_amount: number | null; monthly_amount: number | null;
  annual_amount: number | null; billing_cycle: string; pricing_basis: string; seats: number | null;
  cost_status: string; reminder_days: number; reviewed_at: string | null; updated_at: string | null;
  renewal_decision: string | null; renewal_status: string; reminder_on: string | null;
  synthetic: boolean; flags: string[];
}
export type AuditEvent = {
  id: number; subscription_id: number; kind: string; actor: string; created_at: string;
  details: Record<string, unknown>;
}
export type Meta = { data_mode: 'demo' | 'live'; can_edit: boolean; latest_cost_date: string | null; providers: string[] }
export const decisions = { renew: 'Renew', cancel: 'Cancel', review_needed: 'Review needed', not_applicable: 'Not applicable' }
export type Decision = keyof typeof decisions
export const label = (value: string) => value.replaceAll('_', ' ').replace(/^./, char => char.toUpperCase())
export const formatDate = (value: string | null) => value
  ? new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }).format(new Date(value.length === 10 ? value + 'T12:00:00' : value))
  : '—'
export const money = (value: number | null, currency: string) => value === null ? '—'
  : new Intl.NumberFormat('en-US', { style: 'currency', currency, maximumFractionDigits: 2 }).format(value)

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch((import.meta.env.DEV ? '/api' : '') + path, options)
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    const detail = body.detail
    throw new Error(typeof detail === 'string' ? detail : Array.isArray(detail)
      ? detail.map(item => `${item.loc?.at(-1)?.replaceAll?.('_', ' ') ?? 'Field'} · ${item.msg}`).join(' • ')
      : `Request failed (${response.status}). Try again.`)
  }
  return response.json()
}

export const jsonRequest = (method: 'POST' | 'PUT', body: unknown): RequestInit => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})

export const filterFields = ['provider', 'owner', 'category', 'department', 'status'] as const
export const fieldLabels = { provider: 'Vendor', owner: 'Owner', category: 'Category', department: 'Department', status: 'Status' }
export type Filters = Partial<Record<(typeof filterFields)[number], string>>

export function filterRecords(rows: Subscription[], filters: Filters, query = '', flagged = false) {
  const term = query.trim().toLowerCase()
  return rows.filter(row => (!flagged || row.flags.length > 0)
    && filterFields.every(field => !filters[field] || (row[field] ?? 'Missing') === filters[field])
    && (!term || [row.name, row.provider, row.owner, row.department, row.category].some(value => value?.toLowerCase().includes(term))))
}
