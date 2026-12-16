import { useEffect, useState, type FormEvent } from 'react'
import { ArrowUpRight, Download, RefreshCw } from 'lucide-react'
import { api, formatDate, jsonRequest, label, money, type Subscription } from './subscriptions'

export function useData<T>(path: string) {
  const [result, setResult] = useState<T | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setResult(null)
    setError('')
    api<T>(path, { signal: controller.signal }).then(value => {
      if (!controller.signal.aborted) setResult(value)
    }).catch(failure => {
      if (!controller.signal.aborted) setError((failure as Error).message)
    })
    return () => controller.abort()
  }, [path, revision])
  return { result, error, refresh: () => setRevision(value => value + 1) }
}

export function DataNotice({ error, retry, message = 'Loading…' }: { error: string; retry: () => void; message?: string }) {
  return error ? <div className="notice error" role="alert">{error} <button className="text-button" onClick={retry}><RefreshCw size={14} /> Retry</button></div>
    : <p className="empty" role="status">{message}</p>
}

export function DataStatus({ value }: { value: string }) {
  return <span className={`chip ${['current', 'completed', 'delivered', 'projected'].includes(value) ? 'good'
    : ['partial', 'stale', 'access_denied', 'failed', 'within_7_days', 'unknown'].includes(value) ? 'warning' : ''}`}>{label(value)}</span>
}

type AllocationGroup = { name: string; amount: number; charge_count: number }
type Allocation = { currency: string; as_of: string; groups: AllocationGroup[]; assigned_share_pct: number | null }

export function CostAllocation({ currencies, departmentOnly }: { currencies: string[]; departmentOnly: boolean }) {
  const [dimension, setDimension] = useState(departmentOnly ? 'department' : 'project')
  const [currency, setCurrency] = useState(currencies.includes('USD') ? 'USD' : currencies[0] ?? 'USD')
  const params = new URLSearchParams({ dimension, currency }).toString()
  const data = useData<Allocation>(`/costs/allocation?${params}`)
  const total = Math.max(1, ...(data.result?.groups.map(row => Math.abs(row.amount)) ?? []))
  return <section className="panel">
    <div className="panel-heading"><div><h2>Cost allocation</h2>
      <p>{data.result ? `Month to ${formatDate(data.result.as_of)}${data.result.assigned_share_pct === null ? '' : ` · ${data.result.assigned_share_pct}% allocated`}` : 'Review reported spend by allocation tag.'}</p>
    </div><a className="button secondary" href={`${import.meta.env.DEV ? '/api' : ''}/costs/allocation.csv?${params}`}><Download size={16} /> Export CSV</a></div>
    <div className="cost-controls">
      {!departmentOnly && <label>Group by <select value={dimension} onChange={event => setDimension(event.target.value)}>
        {['project', 'client', 'department', 'owner'].map(value => <option key={value} value={value}>{label(value)}</option>)}</select></label>}
      <label>Currency <select value={currency} onChange={event => setCurrency(event.target.value)}>
        {[...new Set([currency, ...currencies, 'USD', 'ZMW'])].map(value => <option key={value}>{value}</option>)}</select></label>
    </div>
    {!data.result ? <DataNotice error={data.error} retry={data.refresh} /> : data.result.groups.length
      ? <div className="table-scroll"><table><thead><tr><th scope="col">{label(dimension)}</th><th scope="col">Reported cost</th><th scope="col">Charge rows</th></tr></thead>
        <tbody>{data.result.groups.map(row => <tr key={row.name}><th scope="row">{row.name || 'Unallocated'}</th>
          <td><strong>{money(row.amount, currency)}</strong><span aria-hidden="true" className="allocation-bar"><i style={{ width: `${Math.abs(row.amount) * 100 / total}%` }} /></span></td>
          <td>{row.charge_count.toLocaleString()}</td></tr>)}</tbody></table></div>
      : <p className="empty">No reported charges match this view.</p>}
  </section>
}

export type SeatEvidence = {
  key: string; name: string; enabled: number | null; assigned: number; active: number | null; activity_through: string | null;
}
type Invoice = { id: string; date: string; currency: string; amount: string }
type ContractEvidence = { license: SeatEvidence | null; license_status?: string; as_of?: string | null; invoices: Invoice[] }
type Source = {
  id: string; name: string; status: string; succeeded_at: string | null; checked_at: string | null;
  evidence: { seats?: SeatEvidence[]; activity_status?: string; tokens?: number; through?: string; coverage?: string;
    usage?: { scope: string; tokens: number }[] };
}

export function LicenseEvidence({ rows, onLink }: { rows: Subscription[]; onLink?: (seat: SeatEvidence, existing?: Subscription) => void }) {
  const data = useData<Source[]>('/integrations/licenses')
  if (!data.result) return <DataNotice error={data.error} retry={data.refresh} />
  return <div className="stack">{data.result.map(source => <section className="panel" key={source.id}>
    <div className="panel-heading"><div><h2>{source.name}</h2><p>{source.succeeded_at ? `Last successful sync ${formatDate(source.succeeded_at)}` : 'Waiting for the first successful sync.'}</p></div><DataStatus value={source.status} /></div>
    {source.evidence.seats?.length ? <div className="table-scroll"><table><thead><tr><th scope="col">License</th><th scope="col">Purchased</th><th scope="col">Assigned</th><th scope="col">Active in 30 days</th><th scope="col">Register</th></tr></thead>
      <tbody>{source.evidence.seats.map(seat => {
        const linked = rows.find(row => row.license_key === seat.key)
        const candidate = rows.find(row => row.name.toLowerCase() === seat.name.toLowerCase() && !row.license_key)
        return <tr key={seat.key}><th scope="row">{seat.name}</th><td>{seat.enabled?.toLocaleString() ?? 'Unavailable'}</td><td>{seat.assigned.toLocaleString()}</td>
          <td>{seat.active?.toLocaleString() ?? 'Unavailable'}{seat.activity_through && <small>Through {formatDate(seat.activity_through)}</small>}</td>
          <td>{linked ? <a className="text-button" href={`#subscriptions/${linked.id}`}>View record <ArrowUpRight size={14} /></a>
            : onLink ? <button className="text-button" onClick={() => onLink(seat, candidate)}>{candidate ? 'Link record' : 'Add to register'}</button> : 'Unlinked'}</td></tr>
      })}</tbody></table></div> : <p className="empty">License evidence appears here after synchronization.</p>}
  </section>)}</div>
}

export function LinkedEvidence({ row }: { row: Subscription }) {
  const data = useData<ContractEvidence>(`/subscriptions/${row.id}/evidence`)
  if (!row.license_key) return null
  return <section className="panel"><div className="panel-heading"><div><h2>License and invoice evidence</h2></div>
    {data.result?.license_status && <DataStatus value={data.result.license_status} />}</div>
    {!data.result ? <DataNotice error={data.error} retry={data.refresh} /> : <>
      {data.result.license ? <dl className="detail-grid"><div><dt>Plan</dt><dd>{data.result.license.name}</dd></div>
        <div><dt>Purchased</dt><dd>{data.result.license.enabled ?? 'Unavailable'}</dd></div><div><dt>Assigned</dt><dd>{data.result.license.assigned}</dd></div>
        <div><dt>Active in 30 days</dt><dd>{data.result.license.active ?? 'Unavailable'}</dd></div></dl>
        : <p className="empty">Activity evidence is unavailable for this plan.</p>}
      {data.result.invoices.map((invoice, index) => <div className="history-row" key={`${invoice.id}:${index}`}><div><strong>{invoice.id}</strong><small>{formatDate(invoice.date)}</small></div>{money(Number(invoice.amount), invoice.currency)}</div>)}
    </>}
  </section>
}

type IntegrationData = {
  sources: Source[]; azure: { id: string; name: string; groups: number | null; issues: string[] }[];
  azure_billing: { subscription_id: string; subscription: string; status: string; last_reported_date: string | null; queried_days: number }[];
  job: { status?: string; finished_at?: string; reports?: string[]; issues?: Record<string, string>;
    azure?: { subscription_id: string; name: string; status: string; cost_through?: string }[] };
  teams: { configured: boolean; enabled: boolean };
}

type InvoicePreview = { rows: number; provisional_overlap: number; invoice_overlap: number }
function InvoiceUpload() {
  const [csv, setCsv] = useState('')
  const [preview, setPreview] = useState<InvoicePreview | null>(null)
  const [replace, setReplace] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  async function submit(event: FormEvent, dryRun: boolean) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setMessage('')
    try {
      const result = await api<InvoicePreview>('/integrations/invoices', jsonRequest('POST', { csv, preview: dryRun, reconcile: replace }))
      if (dryRun) setPreview(result)
      else {
        setMessage(`${result.rows} verified invoice rows processed.`)
        setPreview(null)
      }
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  return <details className="panel workbench-details"><summary>Import a verified software invoice</summary>
    <form className="stack" onSubmit={event => void submit(event, !preview)}>
      <p className="method-note">Use CSV columns provider, date, cost, currency, charge_type, source_key, and invoice_id. Add resource_external_id to link a license or usage scope.</p>
      <label>Invoice CSV<input type="file" accept=".csv,text/csv" required disabled={busy} onChange={event => {
        const file = event.target.files?.[0]
        setPreview(null); setReplace(false); setError(''); setMessage(''); setCsv('')
        if (file && file.size <= 2_000_000) void file.text().then(setCsv).catch(() => setError('The file could not be opened.'))
        else if (file) setError('Choose a CSV file smaller than 2 MB.')
      }} /></label>
      {preview && <>
        <p role="status">{preview.rows} invoice rows · {preview.provisional_overlap} overlapping provisional rows · {preview.invoice_overlap} overlapping verified rows</p>
        {preview.provisional_overlap > 0 && <label className="checkbox-label"><input type="checkbox" checked={replace} onChange={event => setReplace(event.target.checked)} /> Replace matching provisional rows with verified invoice evidence</label>}
        {preview.invoice_overlap > 0 && <p className="notice">Reconcile overlapping verified invoices before importing this file.</p>}
      </>}
      {error && <p className="notice error" role="alert">{error}</p>}
      {message && <p className="notice" role="status">{message}</p>}
      <div><button className="button primary" disabled={busy || !csv || Boolean(preview && (preview.invoice_overlap || (preview.provisional_overlap && !replace)))}>
        {busy ? 'Processing…' : preview ? 'Publish verified invoice' : 'Preview invoice'}
      </button></div>
    </form>
  </details>
}

export function Integrations({ canManage }: { canManage: boolean }) {
  const data = useData<IntegrationData>('/integrations')
  const [pending, setPending] = useState(false)
  const [action, setAction] = useState('')
  const [actionError, setActionError] = useState('')
  async function sync() {
    setPending(true); setAction(''); setActionError('')
    try {
      await api('/integrations/sync', jsonRequest('POST', {}))
      setAction('Refresh queued. Reload status to see the result.')
      data.refresh()
    } catch (error) { setActionError((error as Error).message) }
    finally { setPending(false) }
  }
  if (!data.result) return <DataNotice error={data.error} retry={data.refresh} />
  const { sources, azure, azure_billing: billing, job, teams } = data.result
  const accounts = new Map(azure.map(row => [row.id, row]))
  for (const row of job.azure ?? []) if (!accounts.has(row.subscription_id)) accounts.set(row.subscription_id,
    { id: row.subscription_id, name: row.name, groups: null, issues: [] })
  return <div className="stack">
    <section className="panel">
      <div className="panel-heading"><div><h2>Source status</h2>
        <p>{job.finished_at ? `Last refresh ${formatDate(job.finished_at)} · ${label(job.status ?? 'unknown')}` : 'Source updates appear after the first worker run.'}</p>
      </div><div className="inline-actions"><button className="button secondary" onClick={data.refresh}><RefreshCw size={15} /> Reload status</button>
        {canManage && <button className="button primary" disabled={pending || ['queued', 'running'].includes(job.status ?? '')} onClick={() => void sync()}>Run refresh</button>}</div></div>
      {action && <p className="notice" role="status">{action}</p>}
      {actionError && <p className="notice error" role="alert">{actionError}</p>}
      {Object.values(job.issues ?? {}).map(issue => <p className="notice warning" key={issue}>{issue}</p>)}
      {sources.map(source => <div className="history-row" key={source.id}><div><strong>{source.name}</strong>
        <small>{source.succeeded_at ? `Last successful sync ${formatDate(source.succeeded_at)}` : 'No synced evidence yet'}</small>
        {source.evidence.tokens !== undefined && <small>{source.evidence.tokens.toLocaleString()} tokens · {source.evidence.coverage} · through {formatDate(source.evidence.through ?? null)}</small>}
        {source.evidence.activity_status && source.evidence.activity_status !== 'current' && <small>Activity report {label(source.evidence.activity_status).toLowerCase()}</small>}
      </div><DataStatus value={source.status} /></div>)}
      <div className="history-row"><div><strong>Microsoft Teams</strong><small>Owner reminders and Finance escalation</small></div>
        <DataStatus value={teams.enabled ? 'enabled' : teams.configured ? 'awaiting_verification' : 'not_configured'} /></div>
    </section>
    <section className="panel">
      <div className="panel-heading"><div><h2>Azure subscription coverage</h2><p>Inventory and billing for enabled subscriptions in The Zig tenant.</p></div></div>
      {accounts.size ? <div className="table-scroll"><table><thead><tr><th scope="col">Subscription</th><th scope="col">Inventory</th><th scope="col">Billing</th><th scope="col">Billing cutoff</th></tr></thead><tbody>
        {[...accounts.values()].map(account => {
          const charge = billing.find(row => row.subscription_id === account.id)
          const imported = job.azure?.find(row => row.subscription_id === account.id)
          return <tr key={account.id}><th scope="row">{account.name}{account.issues.map(issue => <small key={issue}>{issue}</small>)}</th>
            <td>{account.groups === null ? 'Unavailable' : `${account.groups} resource groups`}</td>
            <td><DataStatus value={charge?.status ?? imported?.status ?? 'awaiting_sync'} />{charge && <small>{charge.queried_days} days queried</small>}</td>
            <td>{formatDate(charge?.last_reported_date ?? imported?.cost_through ?? null)}</td></tr>
        })}
      </tbody></table></div> : <p className="empty">Run the first Azure refresh to see coverage.</p>}
    </section>
    {canManage && <InvoiceUpload />}
    {!!job.reports?.length && <section className="panel"><div className="panel-heading"><h2>Management reports</h2></div><div className="action-links">
      {['daily', 'weekly', 'monthly'].map(period => <a className="text-button" key={period} download={`zig-cost-${period}.json`}
        href={`${import.meta.env.DEV ? '/api' : ''}/reports/${period}`}><Download size={15} /> {label(period)} JSON</a>)}
    </div></section>}
  </div>
}
