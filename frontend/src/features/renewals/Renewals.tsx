import { useEffect, useState, type FormEvent } from 'react'
import { RenewalCalendar, SeatChart } from '@/components/charts'
import { InfoTip } from '@/components/info-tip'
import { ArrowUpRight, Bell, CalendarDays, Send } from 'lucide-react'
import { DataPagination, usePaged } from '@/components/data-pagination'
import { AdviceCell, useAdvice } from '@/components/advice'
import { RowActions } from '@/components/row-actions'
import { useAccess } from '@/lib/access'
import { SyncStatus, useM365Status } from '@/components/sync-status'
import { Button } from '@/components/ui/button'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { toast } from '@/components/ui/toast'
import { Status } from '../../SubscriptionUi'
import { api, decisions, formatDate, jsonRequest, label, money, type AuditEvent, type Decision, type Subscription } from '../../subscriptions'

type RenewalsTab = 'queue' | 'cut' | 'reminders'
const lapsing = (row: Subscription) => ['Warning', 'Suspended', 'LockedOut'].includes(row.license_state ?? '')

export function Renewals({ rows, events, canEdit, refresh, onEdit }: {
  rows: Subscription[]; events: AuditEvent[]; canEdit: boolean; refresh: () => Promise<void>; onEdit: (row: Subscription) => void
}) {
  const [tab, setTab] = useState<RenewalsTab>('queue')
  const { isAdmin, canViewWorkspace } = useAccess()
  const [busy, setBusy] = useState(false)
  const { data: m365 } = useM365Status(canViewWorkspace)
  const { data: advice = {} } = useAdvice()
  const live = rows.filter(row => row.status !== 'archived')
  const upcoming = live.filter(row => lapsing(row) || ['due', 'overdue', 'scheduled'].includes(row.renewal_status))
    .sort((a, b) => Number(lapsing(b)) - Number(lapsing(a)) || (a.renewal_date ?? '').localeCompare(b.renewal_date ?? ''))
  const savings = live.filter(row => row.status === 'active' && ((row.unassigned_seats ?? 0) > 0 || row.disabled_holders > 0 || (advice[row.id]?.monthly_saving ?? 0) > 0))
    .map(row => ({ row, saving: advice[row.id]?.monthly_saving
      ?? (row.recurring_amount === null ? null : row.recurring_amount * ((row.unassigned_seats ?? 0) + row.disabled_holders) / (row.billing_cycle === 'annual' ? 12 : 1)) }))
    .sort((a, b) => (b.saving ?? 0) - (a.saving ?? 0))
  const totalSaving = savings.filter(item => item.row.currency === 'USD').reduce((sum, item) => sum + (item.saving ?? 0), 0)
  const advised = Object.values(advice).filter(item => item.currency === 'USD' && item.monthly_saving > 0 && live.some(row => row.id === item.subscription_id))
  const savingsFound = advised.reduce((sum, item) => sum + item.monthly_saving, 0)
  const queue = usePaged(upcoming), cut = usePaged(savings), inbox = usePaged(events)

  async function run(title: string, path: string, done: (result: Record<string, number>) => string) {
    setBusy(true)
    const id = toast.add({ title, type: 'loading', timeout: 0 })
    try {
      const result = await api<Record<string, number>>(path, { method: 'POST' })
      await refresh()
      toast.update(id, { title: done(result), type: 'success', timeout: 5000 })
    } catch (err) { toast.update(id, { title: 'Something went wrong', description: (err as Error).message, type: 'error', timeout: 8000 }) }
    finally { setBusy(false) }
  }
  const check = () => run('Checking reminders', '/renewals/check', result => result.published ? `${result.published} new reminders` : 'Reminders are up to date')
  const notify = () => run('Sending to Teams', '/renewals/notify', result => `${result.accepted_alerts} alerts sent to Teams`)

  return <>{savingsFound > 0 && <div className="savings-found">
    <span>Savings found<InfoTip>Monthly savings if you follow the advice on upcoming renewals: unused seats removed, unused plans cancelled.</InfoTip></span><strong>{money(savingsFound, 'USD')}<small>/month</small></strong>
    <span className="muted">{money(savingsFound * 12, 'USD')} a year across {advised.length} {advised.length === 1 ? 'renewal' : 'renewals'}</span>
  </div>}
  {live.some(row => row.renewal_date) && <section className="panel"><div className="panel-heading"><div><h2>Renewal bills by month<InfoTip>Scheduled renewal amounts by currency, including labeled list prices. Select a currency and hover a bar to see the plans.</InfoTip></h2></div></div>
    <RenewalCalendar rows={live} /></section>}
  <section className="panel">
    <div className="panel-heading items-center">
      <Tabs value={tab} onValueChange={value => setTab(value as RenewalsTab)}>
        <TabsList>
          <TabsTrigger value="queue">Queue <span className="tab-count">{upcoming.length}</span></TabsTrigger>
          <TabsTrigger value="cut">Cut before renewal <span className="tab-count">{savings.length}</span></TabsTrigger>
          <TabsTrigger value="reminders">Reminders <span className="tab-count">{events.length}</span></TabsTrigger>
        </TabsList>
      </Tabs>
      <div className="flex items-center gap-2">
        <SyncStatus />
        {isAdmin && tab === 'reminders' && <Button variant="outline" size="sm" disabled={busy} onClick={check}><Bell /> Check now</Button>}
        {isAdmin && m365?.teams_configured && <Button variant="outline" size="sm" disabled={busy} onClick={notify}><Send /> Send to Teams</Button>}
      </div>
    </div>

    {tab === 'queue' && <>
      <div className="table-scroll"><table><thead><tr><th>Subscription</th><th>Owner</th><th>Renewal</th><th>Billing cost</th><th>Reminder<InfoTip>When the Teams reminder goes out before the renewal date.</InfoTip></th><th>Status</th><th>Advice<InfoTip>Keep, reduce, cancel or review. AI weighs seat use and cost; the saving is calculated, not guessed. Hover a chip for the reasons.</InfoTip></th><th className="w-10"><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>{queue.pageRows.map(row => <tr key={row.id}><td><a className="row-link" href={`#subscriptions/${row.id}`}>{row.name} <ArrowUpRight size={14} /></a><small>{row.provider}</small></td>
          <td>{row.owner ?? <span className="muted">Unassigned</span>}</td><td>{formatDate(row.renewal_date)}</td>
          <td>{row.billing_amount === null ? <span className="warning-text">No price</span> : money(row.billing_amount, row.currency)}</td>
          <td>{formatDate(row.reminder_on)}<small>{row.reminder_days} days before</small></td>
          <td><Status value={lapsing(row) ? row.license_state! : row.renewal_status} />{lapsing(row) && row.seats_assigned ? <small className="warning-text">{row.seats_assigned} users assigned</small> : null}{row.renewal_decision && <small>{label(row.renewal_decision)}</small>}</td>
          <td><AdviceCell advice={advice[row.id]} /></td>
          <td className="text-right"><RowActions row={row} canEdit={canEdit} onEdit={onEdit} /></td></tr>)}</tbody>
      </table></div>{!upcoming.length && <p className="empty">Nothing renewing soon.</p>}
      <DataPagination {...queue} />
    </>}

    {tab === 'cut' && <>
      {totalSaving > 0 && <p className="px-[19px] pb-3 text-sm text-muted-foreground">Up to <strong className="text-foreground">{money(totalSaving, 'USD')}</strong> a month in unused and unusable seats.</p>}
      <SeatChart rows={savings.map(item => item.row)} />
      <div className="table-scroll"><table><thead><tr><th>Plan</th><th>Unused<InfoTip>Seats paid for but not assigned to anyone.</InfoTip></th><th>Disabled holders<InfoTip>Seats held by people whose accounts are disabled, usually leavers.</InfoTip></th><th>Monthly saving<InfoTip>Unused and disabled seats × price per seat.</InfoTip></th><th>Advice</th><th>Renewal</th><th className="w-10"><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>{cut.pageRows.map(({ row, saving }) => <tr key={row.id}><td><a className="row-link" href={`#subscriptions/${row.id}`}>{row.name} <ArrowUpRight size={14} /></a><small>{row.provider}</small></td>
          <td>{row.unassigned_seats ?? 0}</td><td>{row.disabled_holders}</td>
          <td>{saving === null ? <span className="warning-text">No price</span> : money(saving, row.currency)}</td>
          <td><AdviceCell advice={advice[row.id]} /></td>
          <td>{formatDate(row.renewal_date)}</td><td className="text-right"><RowActions row={row} canEdit={canEdit} onEdit={onEdit} /></td></tr>)}</tbody>
      </table></div>{!savings.length && <p className="empty">No unused seats.</p>}
      <DataPagination {...cut} />
    </>}

    {tab === 'reminders' && <>
      {inbox.pageRows.map(event => <div className="inbox-row" key={event.id}><CalendarDays size={19} /><div><a className="row-link" href={`#subscriptions/${event.subscription_id}`}>{String(event.details.name)} <ArrowUpRight size={14} /></a>
        <p>{String(event.details.owner ?? 'Unassigned')} · {formatDate(String(event.details.renewal_date))} · {money(event.details.cost as number | null, String(event.details.currency))} {label(String(event.details.billing_cycle)).toLowerCase()}</p></div>
        <div><Status value={String(event.details.status)} /><small>{formatDate(event.created_at)}</small></div></div>)}
      {!events.length && <p className="empty">No reminders yet.</p>}
      <DataPagination {...inbox} />
    </>}
  </section></>
}

export function RenewalDecision({ row, canEdit, onSaved }: {
  row: Subscription; canEdit: boolean; onSaved: (row: Subscription) => Promise<void>
}) {
  const [error, setError] = useState('')
  const [decision, setDecision] = useState<Decision | ''>((row.renewal_decision ?? '') as Decision | '')
  const [busy, setBusy] = useState(false)
  useEffect(() => { setDecision((row.renewal_decision ?? '') as Decision | '') }, [row.id, row.renewal_decision])
  async function saveDecision(event: FormEvent) {
    event.preventDefault()
    if (!decision) return
    setBusy(true); setError('')
    try {
      const saved = await api<Subscription>(`/subscriptions/${row.id}/decision`, jsonRequest('POST', { decision, renewal_date: row.renewal_date }))
      await onSaved(saved)
    } catch (err) { setError((err as Error).message) }
    finally { setBusy(false) }
  }
  return <section className="panel detail-panel">
      <div className="panel-heading"><div><h2>Renewal decision</h2><p>Record the owner’s decision for this renewal cycle.</p></div><Status value={row.renewal_status} /></div>
      {canEdit && row.renewal_date && row.status === 'active' ? <form className="decision-form" onSubmit={saveDecision}>
        <label>Decision<select aria-label="Decision" value={decision} onChange={event => setDecision(event.target.value as Decision | '')}>
          <option value="">Choose a decision</option>{Object.entries(decisions).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
        </select></label><button className="button primary" disabled={busy || !decision || decision === row.renewal_decision}>{busy ? 'Saving…' : 'Record decision'}</button>
      </form> : <p className="empty">{row.renewal_decision ? label(row.renewal_decision) : 'No decision recorded.'}</p>}
      {error && <p className="notice error" role="alert">{error}</p>}
    </section>
}

export function SubscriptionHistory({ row }: { row: Subscription }) {
  const [history, setHistory] = useState<AuditEvent[]>([])
  const [historyError, setHistoryError] = useState('')
  useEffect(() => {
    let current = true
    setHistoryError('')
    api<AuditEvent[]>(`/subscriptions/${row.id}/history`).then(items => { if (current) setHistory(items) })
      .catch(err => { if (current) setHistoryError(err.message) })
    return () => { current = false }
  }, [row.id, row.updated_at])
  return <section className="panel"><div className="panel-heading"><h2>Activity and reminders</h2></div>
      {historyError && <p className="notice error" role="alert">{historyError}</p>}
      {history.map(item => <div className="history-row" key={item.id}>
        <div><strong>{item.kind === 'reminder' ? 'In-app reminder' : label(item.kind)}</strong><small>{item.actor} · {formatDate(item.created_at)}</small></div>
        <div>{item.kind === 'reminder' ? <Status value={String(item.details.status)} /> : item.kind === 'decision' ? label(String(item.details.to))
          : item.kind === 'updated' ? Object.keys(item.details).map(key => label(key)).join(', ')
          : item.kind === 'advice' ? `${label(String(item.details.action))}${Number(item.details.monthly_saving) ? ` · saves ${money(Number(item.details.monthly_saving), String(item.details.currency))}/mo` : ''}` : null}</div>
      </div>)}
      {!history.length && !historyError && <p className="empty">No recorded activity yet.</p>}
    </section>
}
