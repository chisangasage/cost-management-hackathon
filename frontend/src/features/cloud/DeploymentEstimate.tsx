import { useEffect, useState, type FormEvent } from 'react'
import { api, formatDate, jsonRequest, money } from '../../subscriptions'

type Option = { id: string; label: string }
type DeploymentTarget = { id: string; resource: string; region: string; service: string }
type Region = { value: string; label: string }
type Meter = {
  id: string; service: string; product: string; sku: string; name: string; region: string;
  unit: string; rate: number; tier_minimum: number;
}
type SearchResult = { meters: Meter[]; truncated: boolean }
type Usage = { meter: Meter; search: string; units: string; monthUnits: string }
type Estimate = {
  lines: (Meter & { first_30_days: number; through_month_end: number })[];
  first_30_days: number; through_month_end: number; period_end: string;
  budget_comparison: { method: string | null; baseline: number | null; budget: number; combined: number;
                       status: string; deployment_only: boolean } | null;
  pricing_source: string; explanation: { status: string; note?: string; source_urls?: string[] };
}

const sampleBudget = { id: 'demo-vm-budget', label: 'Sample engineering budget' }
const budgetLabels: Record<string, string> = {
  over_budget: 'At or over budget', near_budget: 'Near budget', within_budget: 'Within budget',
  group_forecast_unavailable: 'Group forecast unavailable',
}
const rate = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 12 })
const meterLabel = (meter: Meter) => [meter.product, meter.sku, meter.name, meter.unit,
  ...(meter.tier_minimum > 0 ? [`tier from ${meter.tier_minimum.toLocaleString()}`] : [])].join(' · ')

export function DeploymentEstimate({ demo, budgets, target, onSaved }: {
  demo: boolean; budgets: Option[]; target?: DeploymentTarget; onSaved?: () => Promise<void>;
}) {
  const [regions, setRegions] = useState<Region[] | null>(null)
  const [regionError, setRegionError] = useState('')
  const [regionRetry, setRegionRetry] = useState(0)
  const [region, setRegion] = useState(target?.region ?? (demo ? 'westeurope' : ''))
  const [search, setSearch] = useState(target?.service ?? (demo ? 'Storage' : ''))
  const [matches, setMatches] = useState<SearchResult | null>(null)
  const [service, setService] = useState('')
  const [meterId, setMeterId] = useState('')
  const [searching, setSearching] = useState(false)
  const [searchError, setSearchError] = useState('')
  const [lines, setLines] = useState<Usage[]>([])
  const [budgetId, setBudgetId] = useState(demo && !target ? sampleBudget.id : '')
  const [result, setResult] = useState<Estimate | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    const request = new AbortController()
    api<Region[]>('/intelligence/deployment-catalog', { signal: request.signal }).then(items => {
      if (!request.signal.aborted) setRegions(demo ? items : [...items, { value: 'global', label: 'Global services' }])
    }).catch(error => {
      if (!request.signal.aborted) setRegionError(error.message)
    })
    return () => request.abort()
  }, [demo, regionRetry])

  function clearResults() {
    setMatches(null)
    setService('')
    setMeterId('')
    setSearchError('')
  }

  async function findPricing(event: FormEvent) {
    event.preventDefault()
    clearResults()
    setSearching(true)
    try {
      const query = new URLSearchParams({ region, search: search.trim() })
      setMatches(await api<SearchResult>(`/intelligence/deployment-meters?${query}`))
    } catch (error) {
      setSearchError((error as Error).message)
    } finally {
      setSearching(false)
    }
  }

  function updateLines(next: Usage[]) {
    setLines(next)
    setResult(null)
    setError('')
  }

  async function estimate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    setResult(null)
    setError('')
    setLoading(true)
    try {
      const request = jsonRequest('POST', {
        meters: lines.map(({ meter, search, units, monthUnits }) => ({
          id: meter.id, region: meter.region, search, units_30_days: units,
          units_through_month_end: monthUnits === '' ? null : monthUnits,
        })),
        budget_id: budgetId || null, additional_to_forecast: fields.has('incremental'), explain: fields.has('explain'),
      })
      if (target) {
        const saved = await api<{ quote: Estimate }>(`/intelligence/tenant-scans/deployments/${encodeURIComponent(target.id)}/estimate`, request)
        setResult(saved.quote)
        await onSaved?.()
      } else {
        setResult(await api<Estimate>('/intelligence/deployment-meter-estimates', request))
      }
    } catch (error) {
      setError((error as Error).message)
    } finally {
      setLoading(false)
    }
  }

  const services = [...new Set(matches?.meters.map(meter => meter.service))].sort()
  const choices = matches?.meters.filter(meter => !service || meter.service === service) ?? []
  const selectedMeter = choices.find(meter => meter.id === meterId)
  const alreadyAdded = lines.some(({ meter }) => meter.id === meterId)
  const comparison = result?.budget_comparison
  const regionName = (code: string) => regions?.find(option => option.value === code)?.label ?? code

  return <section className="panel" aria-labelledby="deployment-estimate-title">
    <div className="panel-heading"><div><h2 id="deployment-estimate-title">{target ? `Estimate ${target.resource}` : 'Estimate a new Azure deployment'}</h2>
      <p>{target ? 'Enter the additional usage from this change. The saved forecast can be checked against settled billing.'
        : 'Find Microsoft pay-as-you-go prices, add the meters your deployment uses, and check its budget impact.'}</p></div>
      {demo && <span className="chip">Sample rates</span>}
    </div>
    <form onSubmit={findPricing}>
      <fieldset className="form-grid estimate-fields" disabled={searching || loading}>
        <label>Azure region<select value={region} disabled={!regions?.length} required onChange={event => {
          setRegion(event.target.value)
          clearResults()
        }}>
          <option value="">{regionError ? 'Regions unavailable' : !regions ? 'Loading Azure regions…' : 'Select a region'}</option>
          {regions?.map(option => <option value={option.value} key={option.value}>{option.label}</option>)}
        </select></label>
        <label>Search Azure pricing<input value={search} type="search" required minLength={2} maxLength={100}
          placeholder="Service, product, SKU or meter" onChange={event => { setSearch(event.target.value); clearResults() }} /></label>
        <div className="estimate-wide"><button className="button" type="submit" disabled={!regions?.length || !region || search.trim().length < 2}>
          {searching ? 'Searching Azure…' : 'Find pricing meters'}
        </button></div>
      </fieldset>
    </form>
    {regionError && <p className="notice error" role="alert">{regionError}{' '}
      <button className="text-button" type="button" onClick={() => { setRegionError(''); setRegionRetry(value => value + 1) }}>Retry</button>
    </p>}
    {searchError && <p className="notice error" role="alert">{searchError}</p>}
    {matches && !choices.length && <p className="method-note" role="status">No matching pricing meters in this region. Try another service name, SKU or region.</p>}
    {choices.length > 0 && <fieldset className="form-grid estimate-fields" disabled={loading}>
      <label>Azure service<select value={service} onChange={event => { setService(event.target.value); setMeterId('') }}>
        <option value="">All matching services</option>
        {services.map(name => <option key={name}>{name}</option>)}
      </select></label>
      <label>Pricing meter<select value={meterId} onChange={event => setMeterId(event.target.value)}>
        <option value="">Select a meter</option>
        {choices.map(meter => <option value={meter.id} key={meter.id}>{meterLabel(meter)}</option>)}
      </select></label>
      <div className="estimate-wide estimate-add">
        <button className="button" type="button" disabled={!selectedMeter || alreadyAdded || lines.length >= 25} onClick={() => {
          if (selectedMeter) updateLines([...lines, { meter: selectedMeter, search: search.trim(), units: '', monthUnits: '' }])
          setMeterId('')
        }}>Add pricing meter</button>
        {selectedMeter && <small>{rate.format(selectedMeter.rate)} per {selectedMeter.unit}</small>}
        {alreadyAdded && <small>Already added. Enter its total usage below.</small>}
        {lines.length >= 25 && <small>This estimate has the maximum of 25 meters.</small>}
        {matches?.truncated && <small>Refine your search to see other matching meters.</small>}
      </div>
    </fieldset>}

    {lines.length > 0 && <form onSubmit={estimate} onChange={() => { setResult(null); setError('') }}>
      <fieldset className="estimate-usage" disabled={loading}>
        <p className="method-note">Enter usage in the displayed billing unit. For a 10K meter, enter 3 for 30,000 units. Enter usage for each selected tier. If month-end usage is blank, ZigOS spreads the 30-day usage evenly over time.</p>
        <div className="table-scroll"><table><thead><tr>
          <th>Pricing meter</th><th>Rate / unit</th><th>First 30 days</th><th>Through month end (optional)</th><th></th>
        </tr></thead><tbody>{lines.map(({ meter, units, monthUnits }, index) => <tr key={meter.id}>
          <td><strong>{meter.name}</strong><small>{meter.service} · {meter.product} · {regionName(meter.region)}</small>
            {meter.tier_minimum > 0 && <small>Tier from {meter.tier_minimum.toLocaleString()}</small>}</td>
          <td>{rate.format(meter.rate)}<small>{meter.unit}</small></td>
          <td><input aria-label={`${meter.name} first 30 days usage`} type="number" min={0.000001} step="any" required value={units}
            onChange={event => updateLines(lines.map((line, position) => position === index ? { ...line, units: event.target.value } : line))} /></td>
          <td><input aria-label={`${meter.name} month-end usage`} type="number" min={0} step="any" value={monthUnits}
            onChange={event => updateLines(lines.map((line, position) => position === index ? { ...line, monthUnits: event.target.value } : line))} /></td>
          <td><button className="text-button" type="button" aria-label={`Remove ${meter.name}`} onClick={() => updateLines(lines.filter(line => line.meter.id !== meter.id))}>Remove</button></td>
        </tr>)}</tbody></table></div>
        <div className="form-grid estimate-fields estimate-budget">
          {!target && <label className="estimate-wide">Resource group budget<select value={budgetId} onChange={event => setBudgetId(event.target.value)}>
            <option value="">Estimate without a budget comparison</option>
            {(demo ? [sampleBudget] : budgets).map(option => <option value={option.id} key={option.id}>{option.label}</option>)}
          </select></label>}
          {(target || budgetId) && <label key={budgetId} className="estimate-wide estimate-check"><input name="incremental" type="checkbox" required />
            {target ? 'These quantities cover the additional usage from this change.' : 'This deployment adds to the selected forecast.'}</label>}
          {!demo && <label className="estimate-wide estimate-check"><input name="explain" type="checkbox" /> Search Microsoft Learn for billing notes with AI</label>}
        </div>
        <div className="estimate-actions"><button className="button primary" type="submit">{loading ? 'Estimating…' : target ? 'Save 30-day forecast' : 'Estimate cost'}</button></div>
      </fieldset>
    </form>}
    {error && <p className="notice error" role="alert">{error}</p>}
    {result && <div aria-live="polite">
      <div className="cost-totals">
        <div><span>First 30 days</span><strong>{money(result.first_30_days, 'USD')}</strong></div>
        <div><span>New spend through {formatDate(result.period_end)}</span><strong>{money(result.through_month_end, 'USD')}</strong></div>
        {comparison && !comparison.deployment_only && <div><span>Resource group · projected month end</span><strong>{money(comparison.combined, 'USD')}</strong></div>}
      </div>
      {comparison && <p className="method-note">
        <span className={`chip ${comparison.status === 'within_budget' ? 'good' : 'warning'}`}>{budgetLabels[comparison.status]}</span>
        {' '}{comparison.deployment_only
          ? `${money(comparison.combined, 'USD')} estimated for the deployment alone against a ${money(comparison.budget, 'USD')} budget.`
          : `${money(comparison.baseline, 'USD')} from ${comparison.method} plus the new deployment, against a ${money(comparison.budget, 'USD')} budget.`}
      </p>}
      <div className="table-scroll"><table><thead><tr><th>Pricing meter</th><th>First 30 days</th><th>Through month end</th></tr></thead>
        <tbody>{result.lines.map(line => <tr key={line.id}>
          <td><strong>{line.name}</strong><small>{line.service} · {rate.format(line.rate)} per {line.unit}</small></td>
          <td>{money(line.first_30_days, 'USD')}</td><td>{money(line.through_month_end, 'USD')}</td>
        </tr>)}</tbody></table></div>
      <p className="method-note">{demo ? 'Sample rates' : 'USD retail rates'} apply to the selected meters. Include every charge your deployment needs. Contract discounts and tax are outside this estimate.</p>
      {result.explanation.note && <p className="method-note">{result.explanation.note}</p>}
      {result.explanation.status === 'unconfigured' && <p className="method-note">AI billing notes need a configured model.</p>}
      {result.explanation.status === 'unavailable' && <p className="method-note">AI billing notes are unavailable.</p>}
      <div className="estimate-sources">
        <a href={result.pricing_source} target="_blank" rel="noreferrer">Azure retail pricing</a>
        {result.explanation.source_urls?.map((url, index) => <a href={url} key={url} target="_blank" rel="noreferrer">Microsoft Learn source {index + 1}</a>)}
      </div>
    </div>}
  </section>
}
