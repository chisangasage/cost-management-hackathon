import { useEffect, useState, type FormEvent } from 'react'
import { ArrowUpRight, Bell, CalendarDays } from 'lucide-react'
import { Status } from '../../SubscriptionUi'
import { api, decisions, formatDate, jsonRequest, label, money, type AuditEvent, type Decision, type Subscription } from '../../subscriptions'

export function Renewals({ rows, events, canEdit, refresh }: { rows: Subscription[]; events: AuditEvent[]; canEdit: boolean; refresh: () => Promise<void> }) {
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const upcoming = rows.filter(row => ['due', 'overdue', 'scheduled'].includes(row.renewal_status)).sort((a, b) => (a.renewal_date ?? '').localeCompare(b.renewal_date ?? ''))
  async function check() {
    setBusy(true); setError(''); setMessage('')
    try {
      const result = await api<{ published: number }>('/renewals/check', { method: 'POST' })
      await refresh()
      setMessage(result.published ? `${result.published} new reminders added.` : 'The inbox is up to date.')
    } catch (err) { setError(String((err as Error).message)) }
    finally { setBusy(false) }
  }
  return <div className="stack">
    <section className="panel"><div className="panel-heading"><div><h2>Renewal queue</h2><p>Review upcoming commitments and record a decision.</p></div></div>
      <div className="table-scroll"><table><thead><tr><th>Subscription</th><th>Owner</th><th>Renewal</th><th>Billing cost</th><th>Reminder date</th><th>Review</th></tr></thead>
        <tbody>{upcoming.map(row => <tr key={row.id}><td><a className="row-link" href={`#subscriptions/${row.id}`}>{row.name} <ArrowUpRight size={14} /></a><small>{row.provider}</small></td>
          <td>{row.owner ?? 'Needs assignment'}</td><td>{formatDate(row.renewal_date)}</td><td>{money(row.billing_amount, row.currency)}</td>
          <td>{formatDate(row.reminder_on)}<small>{row.reminder_days} days ahead</small></td><td><Status value={row.renewal_status} />{row.renewal_decision && <small>{label(row.renewal_decision)}</small>}</td></tr>)}</tbody>
      </table></div>{!upcoming.length && <p className="empty">No renewals awaiting a decision.</p>}
    </section>
    <section className="panel"><div className="panel-heading"><div><h2>In-app reminder inbox</h2><p>Published reminders and records that need an owner.</p></div>
      {canEdit && <button className="button secondary" disabled={busy} onClick={check}><Bell size={16} /> {busy ? 'Checking…' : 'Check for reminders'}</button>}
    </div>
      {message && <p className="notice" role="status">{message}</p>}{error && <p className="notice error" role="alert">{error}</p>}
      {events.map(event => <div className="inbox-row" key={event.id}><CalendarDays size={19} /><div><a className="row-link" href={`#subscriptions/${event.subscription_id}`}>{String(event.details.name)} <ArrowUpRight size={14} /></a>
        <p>{String(event.details.owner ?? 'Unassigned')} · {formatDate(String(event.details.renewal_date))} · {money(event.details.cost as number | null, String(event.details.currency))} {label(String(event.details.billing_cycle)).toLowerCase()}</p></div>
        <div><Status value={String(event.details.status)} /><small>{formatDate(event.created_at)}</small></div></div>)}
      {!events.length && <p className="empty">No reminders have been published yet.</p>}
    </section>
  </div>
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
          : item.kind === 'updated' ? Object.keys(item.details).map(key => label(key)).join(', ') : null}</div>
      </div>)}
      {!history.length && !historyError && <p className="empty">No recorded activity yet.</p>}
    </section>
}
