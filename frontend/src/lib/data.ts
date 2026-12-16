import { QueryClient } from '@tanstack/react-query'
import { toast } from '@/components/ui/toast'
import { api, jsonRequest, type Subscription } from '@/subscriptions'

export const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 30_000 } } })

type SubscriptionChanges = Partial<Pick<Subscription,
  'owner' | 'owner_subject' | 'department' | 'category' | 'status' | 'recurring_amount' |
  'reminder_days' | 'renewal_date' | 'start_date' | 'end_date' | 'cost_status'
>>

export function refreshSubscriptions() {
  window.dispatchEvent(new Event('zig-subscriptions-changed'))
}

export async function updateSubscription(row: Subscription, changes: SubscriptionChanges, done: string) {
  try {
    await api<Subscription>(`/subscriptions/${row.id}`, jsonRequest('PATCH', changes))
    refreshSubscriptions()
    toast.add({ title: done, description: row.name, type: 'success' })
    return true
  } catch (err) {
    toast.add({ title: 'Change not saved', description: (err as Error).message, type: 'error' })
    return false
  }
}
