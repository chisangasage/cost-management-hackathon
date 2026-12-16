import { createContext, useContext } from 'react'
import type { Account, Meta, Subscription } from '@/subscriptions'

export const WorkspaceAccess = createContext<{ account: Account; meta: Meta | undefined } | null>(null)

export function useAccess() {
  const access = useContext(WorkspaceAccess)
  return {
    isAdmin: !!access?.account.scopes.includes('integrations'),
    canViewWorkspace: !!access?.account.scopes.includes('workspace'),
    canManage: (row: Subscription) => !!access?.meta?.can_edit || !!(
      access?.meta?.can_edit_owned && access.account.entra_subject && row.owner_subject === access.account.entra_subject
    ),
  }
}
