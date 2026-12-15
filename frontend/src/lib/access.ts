import { useQuery } from '@tanstack/react-query'
import { api, type Meta, type Profile, type Subscription } from '@/subscriptions'

/** What the signed-in person may do. Finance and admins edit everything; an owner manages their own rows. */
export function useAccess() {
  const { data: meta } = useQuery({ queryKey: ['meta'], queryFn: () => api<Meta>('/meta') })
  const { data: me } = useQuery({ queryKey: ['me'], queryFn: () => api<Profile>('/me'), staleTime: Infinity })
  const canEdit = meta?.can_edit ?? false
  const owns = (row: Subscription) => !!row.owner && !!me
    && [me.email, me.display_name].some(value => value?.toLowerCase() === row.owner!.trim().toLowerCase())
  return { canEdit, isAdmin: canEdit && meta?.role === 'admin', canManage: (row: Subscription) => canEdit || owns(row) }
}
