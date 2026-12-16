import { useQuery } from '@tanstack/react-query'
import { Sparkles } from 'lucide-react'
import { Popover, PopoverContent, PopoverDescription, PopoverHeader, PopoverTitle, PopoverTrigger } from '@/components/ui/popover'
import { toast } from '@/components/ui/toast'
import { queryClient } from '@/lib/data'
import { api, formatDate, money, type Advice, type Subscription } from '@/subscriptions'

const titles = { keep: 'Keep', reduce: 'Reduce seats', cancel: 'Cancel', review: 'Needs a decision' }
const tones = { keep: 'good', reduce: 'warning', cancel: 'warning', review: 'warning' }

export const useAdvice = () => useQuery({ queryKey: ['advice'], queryFn: () => api<Record<string, Advice>>('/renewals/advice') })

export async function requestAdvice(row: Subscription) {
  const id = toast.add({ title: 'Getting advice', description: row.name, type: 'loading', timeout: 0 })
  try {
    const advice = await api<Advice>(`/renewals/${row.id}/advice`, { method: 'POST' })
    queryClient.setQueryData<Record<string, Advice>>(['advice'], current => ({ ...current, [row.id]: advice }))
    const saving = advice.monthly_saving ? ` · saves ${money(advice.monthly_saving, advice.currency)}/mo` : ''
    toast.update(id, { title: `${titles[advice.action]}${saving}`, description: row.name, type: 'success', timeout: 5000 })
  } catch (err) {
    toast.update(id, { title: 'Advice not available', description: (err as Error).message, type: 'error', timeout: 8000 })
  }
}

/** Action chip and saving; the reasons open in a popover. */
export function AdviceCell({ advice }: { advice?: Advice }) {
  if (!advice) return <span className="muted">—</span>
  return <Popover>
    <PopoverTrigger className="grid cursor-pointer justify-items-start gap-0.5 text-left">
      <span className={`chip ${tones[advice.action]}`}>{titles[advice.action]}{advice.action === 'reduce' && advice.seats_to_keep !== null ? ` to ${advice.seats_to_keep}` : ''}</span>
      {advice.monthly_saving > 0 && <small>{money(advice.monthly_saving, advice.currency)}/mo</small>}
    </PopoverTrigger>
    <PopoverContent align="start" className="w-80">
      <PopoverHeader>
        <PopoverTitle className="flex items-center gap-1.5">{advice.source === 'ai' && <Sparkles className="size-3.5 text-primary" />}{titles[advice.action]}</PopoverTitle>
        <PopoverDescription>{advice.source === 'ai' ? 'AI advice' : 'Rule-based'} · {formatDate(advice.created_at)}{advice.monthly_saving > 0 && ` · ${money(advice.annual_saving, advice.currency)} a year`}</PopoverDescription>
      </PopoverHeader>
      <ul className="grid list-disc gap-1 pl-4 text-sm">{advice.reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>
    </PopoverContent>
  </Popover>
}
