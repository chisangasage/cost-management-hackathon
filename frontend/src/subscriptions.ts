export type Subscription = {
  id: number; provider: string; name: string; owner: string | null; department: string | null;
  owner_subject: string | null; license_key: string | null;
  category: string | null; status: string | null; renewal_date: string | null; currency: string;
  recurring_amount: number | null; billing_amount: number | null; monthly_amount: number | null;
  annual_amount: number | null; billing_cycle: string; pricing_basis: string; seats: number | null;
  cost_status: string; reminder_days: number; reviewed_at: string | null; updated_at: string | null;
  renewal_decision: string | null; renewal_status: string; reminder_on: string | null;
  flags: string[]; start_date: string | null; end_date: string | null;
  source: 'manual' | 'm365'; price_source: 'manual' | 'list' | 'none'; license_state: string | null;
  seats_assigned: number | null; unassigned_seats: number | null; disabled_holders: number;
}
export type Seat = { user_id: string; display_name: string | null; user_principal_name: string | null; account_enabled: boolean | null }
export type SyncRun = { last_attempt_at: string | null; last_success_at: string | null; last_error: string | null; detail: Record<string, unknown> | null }
export type M365Status = { available: boolean; teams_configured: boolean; next_sync_hours: number; sync: SyncRun }
export type Person = { id: string; display_name: string | null; email: string | null; job_title: string | null }
export function timeAgo(value: string | null) {
  if (!value) return null
  const minutes = Math.round((Date.now() - new Date(value).getTime()) / 60000)
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.round(minutes / 60)
  return hours < 24 ? `${hours} ${hours === 1 ? 'hour' : 'hours'} ago` : `${Math.round(hours / 24)} days ago`
}
export const priceSources = { manual: 'Entered', list: 'List price', none: 'No price' }
export type AuditEvent = {
  id: number; subscription_id: number; kind: string; actor: string; created_at: string;
  details: Record<string, unknown>;
}
export type ReportedCost = { amount: string; through: string }
export type SpendSource = {
  provider: string; subscription_id: string | null; subscription: string | null; sync_status: string | null;
  queried_days: number | null; costs: Record<string, ReportedCost>;
}
export type WorkspaceSpend = { month_start: string; through: string; sources: SpendSource[] }
export type MicrosoftLicense = { id: string; sku: string; name: string; enabled: number; assigned: number; status: string }
export type MicrosoftLicenses = { status: 'current' | 'cached' | 'access_denied' | 'unavailable'; as_of: string | null; rows: MicrosoftLicense[] }
export type Meta = { can_edit: boolean; can_edit_owned: boolean; can_edit_budget: boolean;
  latest_cost_date: string | null; providers: string[]; currencies: string[] }
export type Account = { id: string; name: string; email: string | null; entra_subject: string | null; scopes: string[]; departments: string[] }
export const decisions = { renew: 'Renew', cancel: 'Cancel', review_needed: 'Review needed', not_applicable: 'Not applicable' }
export type Decision = keyof typeof decisions
export const label = (value: string) => value.replaceAll('_', ' ').replace(/^./, char => char.toUpperCase())
export const formatDate = (value: string | null) => value
  ? new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }).format(new Date(value.length === 10 ? value + 'T12:00:00' : value))
  : '—'
export const money = (value: number | null, currency: string) => value === null ? '—'
  : new Intl.NumberFormat('en-US', { style: 'currency', currency, maximumFractionDigits: 2 }).format(value)

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message)
  }
}

export const apiPath = (path: string) => (import.meta.env.DEV && !path.startsWith('/api/auth/') ? '/api' : '') + path

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(apiPath(path), options)
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/api/auth/')) window.dispatchEvent(new Event('zig-session-expired'))
    const body = await response.json().catch(() => ({}))
    const detail = body.detail
    throw new ApiError(typeof detail === 'string' ? detail : Array.isArray(detail)
      ? detail.map(item => `${item.loc?.at(-1)?.replaceAll?.('_', ' ') ?? 'Field'} · ${item.msg}`).join(' • ')
      : `Request failed (${response.status}). Try again.`, response.status)
  }
  return response.json()
}

export const jsonRequest = (method: 'POST' | 'PUT' | 'PATCH', body: unknown): RequestInit => ({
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

export type AdviceAction = 'keep' | 'reduce' | 'cancel' | 'review'
export type Advice = {
  subscription_id: number; action: AdviceAction; seats_to_keep: number | null; monthly_saving: number; annual_saving: number
  currency: string; reasons: string[]; confidence: 'high' | 'medium' | 'low'; source: 'ai' | 'rules'; created_at: string | null
}
