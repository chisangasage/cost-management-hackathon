import { Status } from '../../SubscriptionUi'
import { formatDate, money, type MicrosoftLicense, type MicrosoftLicenses, type WorkspaceSpend } from '../../subscriptions'

const billingStatus: Record<string, string> = {
  collected: 'Costs synced', group_only: 'Group costs synced', no_cost_rows: 'No cost rows',
  access_denied: 'Access denied', denied: 'Access denied', unauthorized: 'Authentication failed',
  rate_limited: 'Rate limited', request_rejected: 'Request rejected', unavailable: 'Sync unavailable',
}

export function AzureSubscriptions({ spend, error }: { spend: WorkspaceSpend | null; error: string }) {
  const accounts = spend?.sources.filter(row => row.provider === 'Azure' && row.subscription_id) ?? []
  return <section className="panel" aria-labelledby="connected-azure-title">
    <div className="panel-heading"><div><h2 id="connected-azure-title">Azure subscriptions</h2>
      <p>{accounts.length ? `${accounts.length} Azure accounts · ${formatDate(spend?.month_start ?? null)} to ${formatDate(spend?.through ?? null)}`
        : 'Azure billing accounts discovered by the service account.'}</p></div></div>
    {accounts.length ? <div className="table-scroll connected-table"><table>
      <thead><tr><th scope="col">Subscription</th><th scope="col">Month-to-date costs</th><th scope="col">Billing status</th></tr></thead>
      <tbody>{accounts.map(account => <tr key={account.subscription_id}>
        <td><strong>{account.subscription}</strong></td>
        <td>{Object.keys(account.costs).length ? Object.entries(account.costs).map(([currency, cost]) => <div key={currency}>
          <strong>{money(Number(cost.amount), currency)} {currency}</strong><small>Reported through {formatDate(cost.through)}</small>
        </div>) : '—'}</td>
        <td>{account.sync_status ? billingStatus[account.sync_status] ?? account.sync_status : 'Imported billing'}
          {account.queried_days !== null && <small>{account.queried_days} days queried this month</small>}</td>
      </tr>)}</tbody>
    </table></div> : <p className="empty" role="status">{error || (spend ? 'Run an Azure scan to populate this list.' : 'Loading Azure subscriptions…')}</p>}
  </section>
}

export function MicrosoftLicenseList({ licenses, onAdd }: { licenses: MicrosoftLicenses | null; onAdd?: (row: MicrosoftLicense) => void }) {
  return <section className="panel" id="microsoft-licenses" aria-labelledby="microsoft-licenses-title">
    <div className="panel-heading"><div><h2 id="microsoft-licenses-title">Microsoft 365 and Microsoft licences</h2>
      <p>{licenses?.as_of ? `${licenses.rows.length} plans · Updated ${formatDate(licenses.as_of)} · Microsoft Graph` : 'Enabled and assigned seats from Microsoft Graph.'}</p>
    </div>{licenses?.status === 'cached' && <span className="chip warning">Cached</span>}</div>
    {licenses?.rows.length ? <div className="table-scroll connected-table"><table>
      <thead><tr><th scope="col">Licence</th><th scope="col">Enabled seats</th><th scope="col">Assigned seats</th><th scope="col">Status</th>{onAdd && <th scope="col">Action</th>}</tr></thead>
      <tbody>{licenses.rows.map(row => <tr key={row.id}>
        <td><strong>{row.name}</strong>{row.name !== row.sku && <small>{row.sku}</small>}</td>
        <td>{row.enabled.toLocaleString()}</td><td>{row.assigned.toLocaleString()}</td>
        <td><Status value={row.status} /></td>
        {onAdd && <td><button className="text-button" onClick={() => onAdd(row)}>Add to register</button></td>}
      </tr>)}</tbody>
    </table></div> : <p className="empty" role="status">{!licenses ? 'Loading Microsoft licences…' : licenses.status === 'access_denied'
      ? 'Microsoft Graph denied access to the licence inventory.' : licenses.status === 'current' ? 'Microsoft Graph returned no licence plans.'
      : 'Microsoft licence data is temporarily unavailable.'}</p>}
  </section>
}
