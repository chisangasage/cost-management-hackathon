import { useEffect, useRef, useState } from 'react'
import { ShieldCheck } from 'lucide-react'
import { api, money } from '../../subscriptions'

type Verification = {
  billing: {
    status: 'verified' | 'unavailable' | 'no_data'; total?: number | null; change_since_forecast?: number; days?: number;
    meters: { meter: string; product: string; cost: number; usage: number | null; effective_rate: number | null }[];
  };
  app_service: {
    status: 'verified' | 'unavailable'; platform?: string | null; workers?: number | null; sku?: string; location?: string;
    current_plan_30_days?: number | null;
    rates: { platform: string; meter: string; hourly: number; one_worker_30_days: number; one_worker_730_hours: number }[];
  } | null;
}

const rate = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 6 })

export function DeploymentVerification({ changeId }: { changeId: string }) {
  const [result, setResult] = useState<Verification | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])

  async function verify() {
    const controller = new AbortController()
    request.current = controller
    setError('')
    setLoading(true)
    try {
      setResult(await api<Verification>(`/intelligence/tenant-scans/deployments/${encodeURIComponent(changeId)}/verification`,
        { signal: controller.signal }))
    } catch (failure) {
      if (!controller.signal.aborted) setError((failure as Error).message)
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }

  const plan = result?.app_service
  const billing = result?.billing
  const difference = billing?.change_since_forecast ?? 0

  return <section className="deployment-detail-section deployment-verification" aria-labelledby="deployment-verification-heading" aria-busy={loading}>
    <div className="deployment-verification-heading">
      <h3 id="deployment-verification-heading">Azure cost verification</h3>
      <button className="button secondary" type="button" onClick={() => void verify()} disabled={loading}>
        <ShieldCheck size={16} aria-hidden="true" />{loading ? 'Checking Azure…' : 'Verify with Azure'}</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {plan?.status === 'verified' && <div className="deployment-verification-results">
      <h4>Current App Service plan</h4>
      <p>{[plan.sku, plan.location, plan.platform, plan.workers && `${plan.workers} ${plan.workers === 1 ? 'worker' : 'workers'}`].filter(Boolean).join(' · ')}</p>
      {plan.current_plan_30_days != null && <p><strong>{money(plan.current_plan_30_days, 'USD')} USD over 30 days</strong> at the current configuration and public retail rate.</p>}
      {plan.rates.length > 0 ? <div className="table-scroll deployment-retail-table"><table>
        <caption>Public USD rates per worker</caption>
        <thead><tr><th scope="col">Platform</th><th scope="col">Hourly</th><th scope="col">30 days (720 h)</th><th scope="col">730 h</th></tr></thead>
        <tbody>{plan.rates.map(item => <tr key={item.platform}>
          <td><strong>{item.platform}</strong>{plan.platform === item.platform && <small>Current plan</small>}</td>
          <td>{rate.format(item.hourly)}</td><td>{money(item.one_worker_30_days, 'USD')}</td>
          <td>{money(item.one_worker_730_hours, 'USD')}</td>
        </tr>)}</tbody>
      </table></div> : <p>Azure Retail Prices did not return a matching rate for this SKU and region.</p>}
      <p className="deployment-verification-sources"><a className="text-button" href="https://learn.microsoft.com/rest/api/cost-management/retail-prices/azure-retail-prices" target="_blank" rel="noreferrer">Azure Retail Prices</a></p>
    </div>}
    {plan?.status === 'unavailable' && <p>The current App Service configuration could not be verified.</p>}
    {billing?.status === 'verified' && <div className="deployment-verification-results">
      <h4>Azure Cost Management recheck</h4>
      <p><strong>{money(billing.total ?? null, 'USD')} USD</strong> across {billing.days} reported days in the saved billing window.
        {difference !== 0 && ` ${money(Math.abs(difference), 'USD')} ${difference > 0 ? 'above' : 'below'} the amount recorded when the forecast was saved.`}</p>
      <div className="table-scroll deployment-meter-table"><table>
        <caption>Meter charges for this resource</caption>
        <thead><tr><th scope="col">Meter</th><th scope="col">Billed usage</th><th scope="col">Effective rate</th><th scope="col">Reported cost</th></tr></thead>
        <tbody>{billing.meters.map(item => {
          const hourly = plan?.rates.some(variant => variant.meter === item.meter)
          return <tr key={item.meter + item.product}>
            <td><strong>{item.meter}</strong><small>{item.product}</small></td>
            <td>{item.usage == null ? '—' : `${item.usage.toLocaleString()} ${hourly ? 'worker-hours' : 'units'}`}</td>
            <td>{item.effective_rate == null ? '—' : `${rate.format(item.effective_rate)}/${hourly ? 'hour' : 'unit'}`}</td>
            <td>{money(item.cost, 'USD')}</td>
          </tr>
        })}</tbody>
      </table></div>
    </div>}
    {billing?.status === 'no_data' && <p>Azure Cost Management returned no USD meter charges for this window.</p>}
    {billing?.status === 'unavailable' && <p>Azure Cost Management meter details could not be verified.</p>}
  </section>
}
