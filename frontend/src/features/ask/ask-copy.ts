export const pick = <T,>(items: T[]) => items[Math.floor(Math.random() * items.length)]

/** Shown while Ask works and nothing more specific is known yet. */
export const thinkingWords = [
  'Thinking', 'Tallying', 'Crunching numbers', 'Counting seats', 'Reading the ledger', 'Checking licences',
  'Reconciling', 'Weighing renewals', 'Adding it up', 'Cross-checking', 'Balancing the books', 'Following the money',
]

const stepNames: Record<string, [string, string]> = {
  find_subscriptions: ['Searching subscriptions', 'Searched subscriptions'],
  upcoming_renewals: ['Checking renewals', 'Checked renewals'],
  savings: ['Adding up savings', 'Added up savings'],
  seat_holders: ['Looking up seat holders', 'Looked up seat holders'],
  monthly_spend: ['Adding up spend', 'Added up spend'],
}
/** [while running, when done] */
export const steps = (tool: string): [string, string] => stepNames[tool] ?? ['Looking it up', 'Looked it up']

function timeOfDay(now: Date) {
  const hour = now.getHours()
  return hour < 5 ? 'night' : hour < 12 ? 'morning' : hour < 17 ? 'afternoon' : hour < 22 ? 'evening' : 'night'
}

/** Instant, client-side greeting (not sent to the model). */
export function greeting(name?: string, now = new Date()) {
  const who = name ? `, ${name}` : ''
  const options = {
    morning: [`Good morning${who}`, `Morning${who}`],
    afternoon: [`Good afternoon${who}`, `Afternoon${who}`],
    evening: [`Good evening${who}`, `Evening${who}`],
    night: [`Working late${who}?`, `Still up${who}?`],
  }[timeOfDay(now)]
  return pick(options)
}
