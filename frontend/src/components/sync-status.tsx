import { useAccess } from '@/lib/access'
import { useQuery } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { toast } from '@/components/ui/toast'
import { refreshSubscriptions } from '@/lib/data'
import { api, timeAgo, type M365Status } from '@/subscriptions'

export const useM365Status = (enabled: boolean) => useQuery({ enabled,
  queryKey: ['m365-status'], queryFn: () => api<M365Status>('/m365/status'), refetchInterval: 60_000,
})

export async function syncMicrosoft365() {
  const id = toast.add({ title: 'Syncing Microsoft 365', type: 'loading', timeout: 0 })
  try {
    const result = await api<{ plans: number; people?: number; warnings: string[] }>('/m365/sync', { method: 'POST' })
    refreshSubscriptions()
    toast.update(id, { title: 'Microsoft 365 synced', type: 'success', timeout: 5000,
      description: [`${result.plans} plans`, result.people ? `${result.people} people` : null, ...result.warnings].filter(Boolean).join(' · ') })
  } catch (err) {
    toast.update(id, { title: 'Sync failed', description: (err as Error).message, type: 'error', timeout: 8000 })
  }
}

/** "● Synced 25 min ago" with a manual sync button, like the ARM settings page. */
export function SyncStatus() {
  const { isAdmin: canSync, canViewWorkspace } = useAccess()
  const { data, refetch } = useM365Status(canViewWorkspace)
  const [busy, setBusy] = useState(false)
  if (!data?.available) return null
  const { last_success_at, last_error } = data.sync
  const failed = !!last_error
  return <div className="flex items-center gap-3">
    <span className="flex items-center gap-2 font-mono text-[11px] text-muted-foreground">
      <i className={`size-2 rounded-full ${failed ? 'bg-destructive' : last_success_at ? 'bg-[var(--green)]' : 'bg-muted-foreground'}`} />
      {failed ? `Sync failed ${timeAgo(data.sync.last_attempt_at)}` : last_success_at ? `Synced ${timeAgo(last_success_at)}` : 'Not synced yet'}
    </span>
    {canSync && <Button variant="outline" size="sm" disabled={busy} onClick={async () => { setBusy(true); await syncMicrosoft365(); await refetch(); setBusy(false) }}>
      <RefreshCw className={busy ? 'animate-spin' : ''} /> Sync now
    </Button>}
  </div>
}
