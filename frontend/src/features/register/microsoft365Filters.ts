import type { Subscription } from '../../subscriptions'

const fields = ['plan', 'licenseState', 'seats', 'renewal'] as const
type Field = typeof fields[number]
export type Microsoft365Filters = Partial<Record<Field, string>>

const seatLabels: Record<string, string> = {
  available: 'Unassigned seats',
  assigned: 'All seats assigned',
  overassigned: 'More assigned than purchased',
  disabled: 'Seats held by disabled accounts',
  unknown: 'Seat counts unavailable',
}
const renewalLabels: Record<string, string> = {
  due: 'Due soon', overdue: 'Overdue', scheduled: 'Scheduled', decided: 'Decision recorded',
  no_date: 'No renewal date', inactive: 'Plan inactive',
}

export function microsoftLicenseLabel(state: string) {
  return state === 'LockedOut' ? 'Locked out' : state === 'unknown' ? 'Status unavailable' : state
}

const headings: Record<Field, [string, string]> = {
  plan: ['License plan', 'All plans'],
  licenseState: ['Microsoft license status', 'All license statuses'],
  seats: ['Seat assignment', 'All seat assignments'],
  renewal: ['Renewal status', 'All renewal statuses'],
}

function values(row: Subscription, field: Field): string[] {
  switch (field) {
    case 'plan':
      return [row.name]
    case 'licenseState':
      return [row.license_state ?? 'unknown']
    case 'seats': {
      const counts = []
      if (row.seats === null || row.seats_assigned === null) counts.push('unknown')
      else if (row.seats_assigned > row.seats) counts.push('overassigned')
      else if (row.seats_assigned < row.seats) counts.push('available')
      else counts.push('assigned')
      if (row.disabled_holders > 0) counts.push('disabled')
      return counts
    }
    case 'renewal':
      if (!row.renewal_date) return ['no_date']
      return [row.renewal_status === 'unscheduled' ? 'inactive' : row.renewal_status]
  }
}

function optionLabel(field: Field, value: string) {
  if (field === 'licenseState') return microsoftLicenseLabel(value)
  if (field === 'seats') return seatLabels[value] ?? value
  if (field === 'renewal') return renewalLabels[value] ?? value
  return value
}

export function microsoft365Facets(rows: Subscription[], filters: Microsoft365Filters) {
  return fields.map(field => {
    const counts = new Map<string, number>()
    const selected = filters[field]
    if (selected) counts.set(selected, 0)
    for (const row of rows) {
      for (const value of values(row, field)) counts.set(value, (counts.get(value) ?? 0) + 1)
    }
    const options = [...counts].map(([value, count]) => ({ value, count, label: optionLabel(field, value) }))
    options.sort((a, b) => a.label.localeCompare(b.label))
    const [label, all] = headings[field]
    return { field, label, all, options }
  })
}

export function filterMicrosoft365(rows: Subscription[], filters: Microsoft365Filters, query: string) {
  const term = query.trim().toLowerCase()
  return rows.filter(row =>
    fields.every(field => !filters[field] || values(row, field).some(value => value === filters[field]))
    && (!term || [row.name, row.license_key?.replace(/^microsoft365:/i, '')].some(value => value?.toLowerCase().includes(term)))
  )
}
