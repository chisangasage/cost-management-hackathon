import { useState, type FormEvent } from 'react'
import { ArrowUpRight, RefreshCw, Send } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { refreshSubscriptions } from '@/lib/data'
import { api, jsonRequest, label } from '@/subscriptions'

export type ConnectionId = 'microsoft365' | 'azure-devops' | 'openai' | 'claude' | 'teams'
export type Connection = {
  id: ConnectionId; name: string; status: string; succeeded_at: string | null; checked_at: string | null
  configured: boolean; saved: boolean; fields_set?: string[]; identity_configured?: boolean; enabled?: boolean
  test_status?: string | null; delivery_verified?: boolean; message?: string | null
  evidence: { tokens?: number; through?: string; plans?: number; people?: number; warnings?: string[]; activity_status?: string }
}

type Field = { id: string; label: string; secret?: boolean; optional?: boolean; placeholder?: string }
const setup: Record<ConnectionId, { summary: string; help: string; guide: string; fields: Field[] }> = {
  microsoft365: {
    summary: 'License plans, renewal dates, and seat assignments',
    help: 'Use an Entra app from this tenant with Microsoft Graph application permissions LicenseAssignment.Read.All and User.Read.All, then grant admin consent. Reports.Read.All adds activity reporting.',
    guide: 'https://learn.microsoft.com/en-us/graph/api/subscribedsku-list?view=graph-rest-1.0',
    fields: [{ id: 'tenant_id', label: 'Entra tenant ID' }, { id: 'client_id', label: 'Application client ID' },
      { id: 'client_secret', label: 'Client secret value', secret: true }],
  },
  'azure-devops': {
    summary: 'Organization license assignments and recent activity',
    help: 'Add the workspace’s Entra service principal to your Azure DevOps organization and grant it access to read user entitlements.',
    guide: 'https://learn.microsoft.com/en-us/azure/devops/integrate/get-started/authentication/service-principal-managed-identity',
    fields: [{ id: 'organization', label: 'Organization name or URL', placeholder: 'https://dev.azure.com/your-organization' }],
  },
  openai: {
    summary: 'OpenAI organization usage and billing',
    help: 'Create an OpenAI organization Admin API key with access to billing and usage. This connection supplies spend to the dashboard.',
    guide: 'https://platform.openai.com/settings/organization/admin-keys',
    fields: [{ id: 'admin_key', label: 'Organization Admin API key', secret: true }],
  },
  claude: {
    summary: 'Claude organization usage and billing',
    help: 'Use a Claude Enterprise Analytics key with read:analytics or an Admin API key from your Claude Console organization.',
    guide: 'https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api',
    fields: [{ id: 'analytics_key', label: 'Analytics or Admin API key', secret: true }],
  },
  teams: {
    summary: 'Subscription owner reminders and Finance escalation',
    help: 'Use a Power Automate HTTP workflow that allows the workspace’s Entra service principal. Have it return the delivery ID and Teams message ID after posting. Send a test to Finance before enabling reminders.',
    guide: 'https://learn.microsoft.com/en-us/power-automate/oauth-authentication',
    fields: [{ id: 'workflow_url', label: 'Authenticated workflow URL', secret: true },
      { id: 'finance_recipient', label: 'Finance email or Entra object ID' }],
  },
}

export const connectionSummary = (id: ConnectionId) => setup[id].summary
const connectionStatusLabels: Record<string, string> = {
  current: 'Synced', ready_to_sync: 'Ready to sync', partial: 'Synced with warnings', stale: 'Needs refresh',
}
export const connectionStatus = (status: string) => connectionStatusLabels[status] ?? label(status)

const endpoint = (id: ConnectionId) => `/integrations/connections/${id}`

export async function syncProvider(id: ConnectionId) {
  const updated = await api<Connection>(endpoint(id) + '/sync', { method: 'POST' })
  if (id === 'microsoft365') refreshSubscriptions()
  return updated
}

export function ConnectionSetup({ initial, connections, onUpdate, onClose }: {
  initial: ConnectionId; connections: Connection[]; onUpdate: (connection: Connection) => void; onClose: () => void
}) {
  const [provider, setProvider] = useState(initial)
  const [form, setForm] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState<'save' | 'verify' | 'delivery' | null>(null)
  const [feedback, setFeedback] = useState('')
  const [error, setError] = useState('')
  const connection = connections.find(item => item.id === provider)!
  const { fields, guide, summary, help } = setup[provider]
  const isTeams = provider === 'teams'
  const hasIdentity = connection.identity_configured !== false
  const changed = Object.fromEntries(Object.entries(form).filter(([, value]) => value.trim()))

  function select(value: ConnectionId) {
    setProvider(value)
    setForm({})
    setFeedback('')
    setError('')
  }

  async function save(event: FormEvent) {
    event.preventDefault()
    setBusy('save'); setError(''); setFeedback('')
    try {
      if (Object.keys(changed).length) {
        onUpdate(await api<Connection>(endpoint(provider), jsonRequest('PUT', changed)))
        setForm({})
      }
      if (isTeams) {
        setFeedback('Workflow saved. Send a test to Finance to verify delivery.')
      } else {
        const updated = await syncProvider(provider)
        onUpdate(updated)
        setFeedback(connectionStatus(updated.status))
      }
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(null) }
  }

  async function verify() {
    setBusy('verify'); setError(''); setFeedback('')
    try {
      const result = await api<{ status: string; connection: Connection }>(endpoint('teams') + '/test', { method: 'POST' })
      onUpdate(result.connection)
      if (result.status === 'delivered') setFeedback('Test delivered. You can now enable reminders.')
      else if (result.status === 'accepted') setError('The workflow accepted the test. Check the run and return the Teams message ID to confirm delivery.')
      else setError(`Test ${label(result.status).toLowerCase()}. Check the workflow run and its authentication settings.`)
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(null) }
  }

  async function changeDelivery() {
    setBusy('delivery'); setError(''); setFeedback('')
    try {
      const updated = await api<Connection>(endpoint('teams') + '/delivery', jsonRequest('PUT', { enabled: !connection.enabled }))
      onUpdate(updated)
      setFeedback(updated.enabled ? 'Renewal reminders enabled.' : 'Renewal reminders paused.')
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(null) }
  }

  return <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
    <DialogContent className="integration-dialog sm:max-w-xl" showCloseButton={!busy}>
      <DialogHeader><DialogTitle>Integration setup</DialogTitle><DialogDescription>{summary}</DialogDescription></DialogHeader>
      <form className="integration-form" onSubmit={save} autoComplete="off">
        <label>Provider <select value={provider} disabled={!!busy} onChange={event => select(event.target.value as ConnectionId)}>
          {connections.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        <div className="integration-help"><p>{help}</p><a className="text-button" href={guide} target="_blank" rel="noreferrer">Provider setup guide <ArrowUpRight size={14} /></a></div>
        {!hasIdentity && <p className="notice warning">The workspace Entra service principal must be configured before this provider can connect.</p>}
        {connection.configured && <p className="method-note">Leave existing fields blank to keep their current values.</p>}
        {fields.map(field => {
          const exists = connection.fields_set?.includes(field.id)
          return <label key={field.id}>{field.label}<input
            type={field.secret ? 'password' : 'text'} autoComplete={field.secret ? 'new-password' : 'off'}
            required={!field.optional && !exists} value={form[field.id] ?? ''} disabled={!!busy} maxLength={4096}
            placeholder={exists ? 'Already configured' : field.placeholder}
            onChange={event => setForm(values => ({ ...values, [field.id]: event.target.value }))} /></label>
        })}
        {feedback && <p className="notice" role="status">{feedback}</p>}
        {error && <p className="notice error" role="alert">{error}</p>}
        <DialogFooter>
          <DialogClose render={<Button variant="outline" type="button" disabled={!!busy} />}>Close</DialogClose>
          {isTeams && connection.saved && !Object.keys(changed).length && <>
            <Button variant="outline" type="button" disabled={!!busy || !hasIdentity} onClick={() => void verify()}>
              <Send /> {busy === 'verify' ? 'Sending test…' : 'Send test to Finance'}
            </Button>
            {(connection.delivery_verified || connection.enabled) && <Button type="button" disabled={!!busy} onClick={() => void changeDelivery()}>
              {connection.enabled ? 'Pause reminders' : 'Enable reminders'}
            </Button>}
          </>}
          {(!isTeams || !connection.saved || Object.keys(changed).length > 0) && <Button type="submit"
            disabled={!!busy || (!hasIdentity && !isTeams) || (isTeams && !Object.keys(changed).length)}>
            {!isTeams && <RefreshCw className={busy === 'save' ? 'animate-spin' : ''} />}
            {busy === 'save' ? 'Working…' : isTeams ? 'Save workflow' : Object.keys(changed).length ? 'Save and sync' : 'Sync now'}
          </Button>}
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
}
