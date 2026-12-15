import { apiBase, authHeader, recoverSession } from '@/lib/auth'
export type Subscription = {
  id: number; provider: string; name: string; owner: string | null; department: string | null;
  category: string | null; status: string | null; renewal_date: string | null; currency: string;
  recurring_amount: number | null; billing_amount: number | null; monthly_amount: number | null;
  annual_amount: number | null; billing_cycle: string; pricing_basis: string; seats: number | null;
  cost_status: string; reminder_days: number; reviewed_at: string | null; updated_at: string | null;
  renewal_decision: string | null; renewal_status: string; reminder_on: string | null;
  synthetic: boolean; flags: string[]; start_date: string | null; end_date: string | null;
  source: 'manual' | 'm365'; price_source: 'manual' | 'list' | 'none'; license_state: string | null;
  seats_assigned: number | null; unassigned_seats: number | null; disabled_holders: number;
}
export type Seat = { user_id: string; display_name: string | null; user_principal_name: string | null; account_enabled: boolean | null }
export type SyncRun = { last_attempt_at: string | null; last_success_at: string | null; last_error: string | null; detail: Record<string, unknown> | null }
export type M365Status = { available: boolean; teams_configured: boolean; next_sync_hours: number; sync: SyncRun }
export type Person = { id: string; display_name: string | null; email: string | null; job_title: string | null }
export type Role = 'viewer' | 'finance' | 'admin'
export type Profile = { display_name: string | null; email: string | null; job_title: string | null; department: string | null; role: Role; photo: string | null }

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
export type Meta = { data_mode: 'demo' | 'live'; can_edit: boolean; role: Role; auth_mode: 'zigos' | 'local' | 'off'; latest_cost_date: string | null; providers: string[] }
export const decisions = { renew: 'Renew', cancel: 'Cancel', review_needed: 'Review needed', not_applicable: 'Not applicable' }
export type Decision = keyof typeof decisions
export const label = (value: string) => value.replaceAll('_', ' ').replace(/^./, char => char.toUpperCase())
export const formatDate = (value: string | null) => value
  ? new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }).format(new Date(value.length === 10 ? value + 'T12:00:00' : value))
  : '—'
export const money = (value: number | null, currency: string) => value === null ? '—'
  : new Intl.NumberFormat('en-US', { style: 'currency', currency, maximumFractionDigits: 2 }).format(value)

export async function api<T>(path: string, options?: RequestInit, retried = false): Promise<T> {
  const response = await fetch(apiBase + path, { ...options, headers: { ...options?.headers, ...authHeader() } })
  if (response.status === 401 && !retried && await recoverSession()) return api(path, options, true)
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    const detail = body.detail
    throw new Error(typeof detail === 'string' ? detail : Array.isArray(detail)
      ? detail.map(item => `${item.loc?.at(-1)?.replaceAll?.('_', ' ') ?? 'Field'} · ${item.msg}`).join(' • ')
      : `Request failed (${response.status}). Try again.`)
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
