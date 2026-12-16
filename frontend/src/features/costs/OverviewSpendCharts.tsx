import { useEffect, useId, useRef, useState, type PointerEvent } from 'react'
import { X } from 'lucide-react'
import { DataNotice } from '../../WorkspaceData'
import { api, formatDate, money } from '../../subscriptions'

const dimensions = [
  ['service', 'Service'], ['location', 'Location'], ['resource', 'Resource'],
  ['group', 'Resource group'], ['subscription', 'Subscription'], ['vendor', 'Vendor'],
] as const

const colors = ['var(--orange)', '#6386db', '#2f9d82', '#a574d7', 'var(--pink)', '#b58d28']
const otherColor = 'var(--muted)'
const otherKey = '__remaining_cost_categories__'

type Series = { id: string; name: string; detail: string | null; total: number; daily: Record<string, number> }
type SpendChart = { from_date: string; through_date: string; currency: string; series: Series[] }
type Slice = { id: string; name: string; detail: string | null; total: number; color: string }

const compactDate = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' })

export function DailyTrend({ data, series, selected }: {
  data: Pick<SpendChart, 'from_date' | 'through_date' | 'currency'>; series: Pick<Series, 'daily'>[]; selected: string
}) {
  const titleId = useId()
  const plot = useRef<SVGSVGElement>(null)
  const [width, setWidth] = useState(600)
  const [inspecting, setInspecting] = useState<number | null>(null)
  useEffect(() => {
    const element = plot.current
    if (!element) return
    const observer = new ResizeObserver(entries => setWidth(Math.max(280, Math.round(entries[0].contentRect.width))))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  const start = Date.parse(data.from_date)
  const end = Date.parse(data.through_date)
  const dayDuration = 86_400_000
  const totals = new Map<string, number>()
  series.forEach(group => Object.entries(group.daily).forEach(([day, amount]) => totals.set(day, (totals.get(day) ?? 0) + amount)))
  const points = Array.from({ length: Math.max(0, 1 + Math.round((end - start) / dayDuration)) }, (_, index) => {
    const day = new Date(start + index * dayDuration).toISOString().slice(0, 10)
    return { day, amount: totals.get(day) ?? null }
  })
  const values = [...totals.values()]
  const lower = Math.min(0, ...values)
  const upper = Math.max(0, ...values) || (lower === 0 ? 1 : 0)
  const left = 60, right = width - 15, top = 18, bottom = 177
  const x = (index: number) => points.length === 1 ? (left + right) / 2 : left + index * (right - left) / Math.max(1, points.length - 1)
  const y = (amount: number) => bottom - (amount - lower) / (upper - lower) * (bottom - top)
  const path = points.map((point, index) => point.amount === null ? '' :
    `${index === 0 || points[index - 1].amount === null ? 'M' : 'L'}${x(index)} ${y(point.amount)}`).join(' ')
  const active = Math.min(inspecting ?? points.map(point => point.amount !== null).lastIndexOf(true), points.length - 1)
  const point = points[active]
  const tickCount = Math.min(points.length, width < 460 ? 3 : 5)
  const dateTicks = Array.from({ length: tickCount }, (_, index) => Math.round(index * (points.length - 1) / Math.max(1, tickCount - 1)))
  const axisMoney = new Intl.NumberFormat('en-US', {
    style: 'currency', currency: data.currency, notation: 'compact', maximumFractionDigits: 2,
  })
  function inspectDay(event: PointerEvent<SVGSVGElement>) {
    if (!points.length) return
    const bounds = event.currentTarget.getBoundingClientRect()
    const position = (event.clientX - bounds.left) / bounds.width * width
    setInspecting(Math.max(0, Math.min(points.length - 1, Math.round((position - left) * (points.length - 1) / (right - left)))))
  }
  return <section className="spend-trend" aria-labelledby={titleId}>
    <header className="spend-chart-heading">
      <div><h3 id={titleId}>Daily spend</h3><p>{selected || 'All matching charges'}</p></div>
      {point && <output className="spend-day" aria-live="polite"><small>{formatDate(point.day)}</small>
        <strong>{point.amount === null ? 'No charge records' : money(point.amount, data.currency)}</strong></output>}
    </header>
    <svg ref={plot} className="spend-line" viewBox={`0 0 ${width} 211`} tabIndex={points.length ? 0 : undefined}
      role="group" aria-label="Daily spend line chart. Use the left and right arrow keys to inspect a day."
      onBlur={() => setInspecting(null)} onPointerLeave={event => { if (event.pointerType !== 'touch') setInspecting(null) }}
      onPointerMove={inspectDay} onPointerDown={inspectDay}
      onKeyDown={event => {
        if (!points.length || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
        event.preventDefault()
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? points.length - 1 : active + (event.key === 'ArrowLeft' ? -1 : 1)
        setInspecting(Math.max(0, Math.min(points.length - 1, next)))
      }}>
      {[0, 1, 2, 3].map(index => {
        const amount = upper - index * (upper - lower) / 3
        return <g key={index}><line className="spend-gridline" x1={left} x2={right} y1={y(amount)} y2={y(amount)} />
          <text x={left - 8} y={y(amount) + 4} textAnchor="end">{axisMoney.format(amount)}</text></g>
      })}
      {dateTicks.map((index, tick) => <text key={index} x={x(index)} y={bottom + 23}
        textAnchor={tickCount === 1 ? 'middle' : tick === 0 ? 'start' : tick === tickCount - 1 ? 'end' : 'middle'}>
        {compactDate.format(new Date(points[index].day))}
      </text>)}
      <path className="spend-series" d={path} />
      {points.map(({ day, amount }, index) => amount !== null && <circle key={day} className="spend-point" cx={x(index)} cy={y(amount)} r={2.3} />)}
      {point && <line className="spend-crosshair" x1={x(active)} x2={x(active)} y1={top} y2={bottom} />}
      {point && point.amount !== null && <circle className="spend-active-point" cx={x(active)} cy={y(point.amount)} r={5} />}
    </svg>
  </section>
}

export function OverviewSpendCharts({ provider, subscription, currency, refreshVersion }: {
  provider: string; subscription: string; currency: string; refreshVersion: number;
}) {
  const [period, setPeriod] = useState('month')
  const [dimension, setDimension] = useState('service')
  const [focus, setFocus] = useState<string | null>(null)
  const [hover, setHover] = useState<string | null>(null)
  const [revision, setRevision] = useState(0)
  const [response, setResponse] = useState<{ path: string; data: SpendChart } | null>(null)
  const [failure, setFailure] = useState<{ path: string; message: string } | null>(null)
  const query = new URLSearchParams({ currency, provider, subscription, dimension, period })
  const path = `/intelligence/workspace-spend/chart?${query}`

  useEffect(() => {
    const controller = new AbortController()
    let timer: number | undefined
    async function load() {
      setFailure(null)
      try {
        const data = await api<SpendChart>(path, { signal: controller.signal })
        if (!controller.signal.aborted) setResponse({ path, data })
      } catch (error) {
        if (!controller.signal.aborted) setFailure({ path, message: (error as Error).message })
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(load, 60_000)
      }
    }
    void load()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [path, refreshVersion, revision])

  const data = response?.path === path ? response.data : null
  const error = failure?.path === path ? failure.message : ''
  const series = data?.series ?? []
  const positive = series.filter(row => row.total > 0)
  const tail = positive.slice(colors.length)
  const slices: Slice[] = positive.slice(0, colors.length).map((row, index) => ({ ...row, color: colors[index] }))
  if (tail.length) slices.push({ id: otherKey, name: 'Other categories', detail: null, color: otherColor,
    total: tail.reduce((sum, row) => sum + row.total, 0) })
  const sliceTotal = slices.reduce((sum, row) => sum + row.total, 0)
  const netTotal = series.reduce((sum, row) => sum + row.total, 0)
  const selected = focus === otherKey ? slices.find(row => row.id === focus) : series.find(row => row.id === focus)
  const selectedSeries = selected ? selected.id === otherKey ? tail : series.filter(row => row.id === selected.id) : series
  const highlighted = slices.find(row => row.id === hover)
  const choose = (id: string) => setFocus(current => current === id ? null : id)
  let offset = 0

  return <section className="panel spend-charts" aria-labelledby="spend-charts-title">
    <div className="panel-heading"><div><h2 id="spend-charts-title">Spend analysis</h2>
      <p>Reported charges · {currency}{data && data.through_date >= data.from_date && ` · ${formatDate(data.from_date)} to ${formatDate(data.through_date)}`}</p></div></div>
    <div className="cost-controls spend-controls">
      <label>Date range<select value={period} onChange={event => { setPeriod(event.target.value); setFocus(null) }}>
        <option value="month">Month to date</option><option value="7">Last 7 days</option>
        <option value="30">Last 30 days</option><option value="90">Last 90 days</option>
      </select></label>
      <label>Break down by<select value={dimension} onChange={event => { setDimension(event.target.value); setFocus(null) }}>
        {dimensions.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>
      {selected && <button className="button secondary" onClick={() => setFocus(null)}><X size={14} aria-hidden="true" />Clear {selected.name}</button>}
    </div>
    {!data ? <DataNotice error={error} retry={() => setRevision(value => value + 1)} message="Loading spend charts…" /> :
      !series.length ? <p className="empty" role="status">No reported charges for these filters and dates.</p> :
      <div className="spend-chart-grid">
        <DailyTrend key={`${path}:${selected?.id ?? ''}`} data={data} series={selectedSeries} selected={selected?.name ?? ''} />
        <section className="spend-breakdown" aria-labelledby="spend-breakdown-title">
          <header className="spend-chart-heading"><div><h3 id="spend-breakdown-title">Cost breakdown</h3>
            <p>Select a category to see its daily spend.</p></div></header>
          <div className="spend-breakdown-body">
            <div className="spend-ring">
              <svg viewBox="0 0 180 180" role="img" aria-label="Donut chart of positive reported costs">
                <circle cx="90" cy="90" r="67" fill="none" stroke="var(--line)" strokeWidth="28" />
                {slices.map(row => {
                  const percent = row.total / sliceTotal * 100
                  const start = offset
                  offset += percent
                  return <circle className="spend-slice" key={row.id} cx="90" cy="90" r="67" fill="none" stroke={row.color}
                    strokeWidth="28" pathLength="100" strokeDasharray={`${percent} ${100 - percent}`} strokeDashoffset={-start}
                    transform="rotate(-90 90 90)" opacity={selected && selected.id !== row.id && row.id !== hover ? 0.36 : 1}
                    onPointerEnter={() => setHover(row.id)} onPointerLeave={() => setHover(null)} onClick={() => choose(row.id)}>
                    <title>{row.name} · {money(row.total, currency)}</title></circle>
                })}
              </svg>
              <div className="spend-ring-total"><small>{highlighted?.name ?? 'Net spend'}</small>
                <strong>{money(highlighted?.total ?? netTotal, currency)}</strong></div>
            </div>
            <div className="spend-legend">
              {slices.map(row => <button key={row.id} className="spend-legend-item" aria-pressed={selected?.id === row.id}
                onFocus={() => setHover(row.id)} onBlur={() => setHover(null)}
                onMouseEnter={() => setHover(row.id)} onMouseLeave={() => setHover(null)} onClick={() => choose(row.id)}>
                <i style={{ backgroundColor: row.color }} aria-hidden="true" /><span>{row.name}{row.detail && <small>{row.detail}</small>}</span>
                <strong>{money(row.total, currency)}</strong>
              </button>)}
              {(tail.length > 0 || positive.length < series.length) && <label className="spend-category-picker">All categories
                <select value={selected && selected.id !== otherKey ? selected.id : ''} onChange={event => setFocus(event.target.value || null)}>
                  <option value="">Choose a category</option>
                  {series.map(row => <option key={row.id} value={row.id}>{row.name}{row.detail ? ` · ${row.detail}` : ''} · {money(row.total, currency)}</option>)}
                </select>
              </label>}
            </div>
          </div>
          {positive.length < series.length && <p className="method-note spend-note">The donut shows positive category totals. Net spend includes credits.</p>}
        </section>
      </div>}
    {data && error && <p className="notice" role="status">The latest refresh failed. Displaying the last reported charges.</p>}
    {data && series.length > 0 && ['service', 'location'].includes(dimension) && <p className="method-note spend-source-note">Azure service and location groupings use resource inventory.</p>}
  </section>
}
