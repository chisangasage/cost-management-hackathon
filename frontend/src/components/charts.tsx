import { useState } from 'react'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { money, type Subscription } from '@/subscriptions'

const axis = { stroke: 'var(--muted)', fontSize: 11, tickLine: false, axisLine: false } as const
const compact = (value: number) => Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(value)

function Tip({ title, lines }: { title: string; lines: [string, string, string?][] }) {
  return <div className="chart-tip"><strong>{title}</strong>
    {lines.map(([label, value, color]) => <span key={label}>{color && <i style={{ background: color }} />}{label}<b>{value}</b></span>)}</div>
}

/** What each of the next 12 months will bill at renewal (USD plans with a price). */
export function RenewalCalendar({ rows }: { rows: Subscription[] }) {
  const [selected, setSelected] = useState('USD')
  const upcoming = rows.filter(row => row.status === 'active' && row.renewal_date && row.billing_amount !== null &&
    !['cancel', 'not_applicable'].includes(row.renewal_decision ?? ''))
  const currencies = [...new Set(upcoming.map(row => row.currency))].sort()
  const currency = currencies.includes(selected) ? selected : currencies[0]
  if (!currency) return <p className="empty">No priced renewals are scheduled.</p>
  const start = new Date(); start.setDate(1)
  const months = Array.from({ length: 12 }, (_, index) => {
    const date = new Date(start.getFullYear(), start.getMonth() + index, 1)
    return { key: `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}`,
      label: date.toLocaleDateString('en-GB', { month: 'short' }), year: date.getFullYear(), total: 0, plans: [] as string[] }
  })
  for (const row of upcoming) {
    if (row.currency !== currency || !row.renewal_date || row.billing_amount === null) continue
    const month = months.find(item => row.renewal_date!.startsWith(item.key))
    if (month) { month.total += row.billing_amount; month.plans.push(row.name) }
  }
  return <div className="chart" aria-label="Renewal bills by month for the next 12 months">
    <label className="chart-filter">Currency <select value={currency} onChange={event => setSelected(event.target.value)}>
      {currencies.map(code => <option key={code} value={code}>{code}</option>)}
    </select></label>
    {months.some(month => month.plans.length) ? <ResponsiveContainer width="100%" height={180}>
      <BarChart data={months} margin={{ top: 8, right: 8, bottom: 0, left: 0 }} barCategoryGap="28%">
        <CartesianGrid vertical={false} stroke="var(--line)" strokeOpacity={0.6} />
        <XAxis dataKey="label" {...axis} />
        <YAxis tickFormatter={compact} width={44} {...axis} />
        <Tooltip cursor={{ fill: 'var(--subtle)' }} content={({ active, payload }) => {
          const month = active && payload?.[0]?.payload as typeof months[number] | undefined
          if (!month) return null
          return <Tip title={`${month.label} ${month.year}`} lines={[['Renewal bills', money(month.total, currency)],
            ...month.plans.slice(0, 4).map((plan): [string, string] => [plan, '']), ...(month.plans.length > 4 ? [[`+${month.plans.length - 4} more`, ''] as [string, string]] : [])]} />
        }} />
        <Bar dataKey="total" name="Renewal bills" fill="var(--chart-1)" radius={[4, 4, 0, 0]} maxBarSize={36} />
      </BarChart>
    </ResponsiveContainer> : <p className="empty">No priced renewals in the next 12 months for {currency}.</p>}
  </div>
}

const seatSeries = [
  { key: 'used', label: 'In use', color: 'var(--chart-neutral)' },
  { key: 'unused', label: 'Unassigned', color: 'var(--chart-1)' },
  { key: 'disabled', label: 'Disabled holders', color: 'var(--chart-2)' },
] as const

/** Seats per plan: in use, unassigned, and held by disabled accounts. */
export function SeatChart({ rows }: { rows: Subscription[] }) {
  const plans = rows.filter(row => row.seats_assigned !== null && row.seats)
    .sort((a, b) => ((b.unassigned_seats ?? 0) + b.disabled_holders) - ((a.unassigned_seats ?? 0) + a.disabled_holders))
  const data = plans.slice(0, 8).map(row => {
    const disabled = row.disabled_holders, unused = row.unassigned_seats ?? 0
    return { name: row.name, used: Math.max(0, (row.seats ?? 0) - unused - disabled), unused, disabled }
  })
  if (!data.length) return null
  return <div className="chart" aria-label="Seats per plan: in use, unassigned and held by disabled accounts">
    <div className="chart-legend">{plans.length > 8 && <span>8 plans with the most unused seats</span>}{seatSeries.map(item => <span key={item.key}><i style={{ background: item.color }} />{item.label}</span>)}</div>
    <ResponsiveContainer width="100%" height={data.length * 34 + 24}>
      <BarChart data={data} layout="vertical" margin={{ top: 0, right: 12, bottom: 0, left: 0 }} barCategoryGap="30%">
        <CartesianGrid horizontal={false} stroke="var(--line)" strokeOpacity={0.6} />
        <XAxis type="number" allowDecimals={false} {...axis} />
        <YAxis type="category" dataKey="name" width={190} {...axis} tick={{ fill: 'var(--text)', fontSize: 12 }} />
        <Tooltip cursor={{ fill: 'var(--subtle)' }} content={({ active, payload }) => {
          const row = active && payload?.[0]?.payload as typeof data[number] | undefined
          if (!row) return null
          return <Tip title={row.name} lines={seatSeries.map(item => [item.label, String(row[item.key]), item.color])} />
        }} />
        {seatSeries.map((item, index) => <Bar key={item.key} dataKey={item.key} name={item.label} stackId="seats" fill={item.color}
          stroke="var(--panel)" strokeWidth={2} radius={index === seatSeries.length - 1 ? [0, 4, 4, 0] : 0} />)}
      </BarChart>
    </ResponsiveContainer>
  </div>
}
