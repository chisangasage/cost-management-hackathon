import { QueryClient } from '@tanstack/react-query'
import { createCollection } from '@tanstack/react-db'
import { queryCollectionOptions } from '@tanstack/query-db-collection'
import { toast } from '@/components/ui/toast'
import { api, jsonRequest, type Subscription } from '@/subscriptions'

export const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 30_000, refetchOnWindowFocus: true } } })

/** Fields a row action may change; the server recomputes flags, totals and renewal status. */
export type SubscriptionChanges = Partial<Pick<Subscription,
  'owner' | 'department' | 'category' | 'status' | 'recurring_amount' | 'reminder_days' | 'renewal_date' | 'start_date' | 'end_date' | 'cost_status'>>

/**
 * The subscription register as a local collection: an action changes the row on screen at once,
 * then the server's saved row replaces the optimistic one (or the change rolls back on error).
 */
export const subscriptions = createCollection(queryCollectionOptions({
  queryKey: ['subscriptions'],
  queryFn: () => api<Subscription[]>('/subscriptions'),
  queryClient,
  getKey: (row: Subscription) => row.id,
  onUpdate: async ({ transaction, collection }) => {
    for (const mutation of transaction.mutations) {
      const saved = await api<Subscription>(`/subscriptions/${mutation.key}`, jsonRequest('PATCH', mutation.changes))
      await collection.utils.writeUpsert(saved)
    }
  },
}))

/** Apply a row action with a toast that confirms it or explains the failure. */
export function updateSubscription(row: Subscription, changes: SubscriptionChanges, done: string) {
  const tx = subscriptions.update(row.id, draft => { Object.assign(draft, changes) })
  tx.when('settled')
    .then(() => toast.add({ title: done, description: row.name, type: 'success' }))
    .catch((err: Error) => toast.add({ title: 'Change not saved', description: err.message, type: 'error' }))
  return tx
}

/** Put a row the server returned (create, full edit, decision) into the collection. */
export function upsertSubscription(row: Subscription) {
  return subscriptions.utils.writeUpsert(row)
}

export const refreshSubscriptions = () => subscriptions.utils.refetch()
