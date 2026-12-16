import { useQuery } from '@tanstack/react-query'
import { LinesSkeleton } from '@/components/skeletons'
import { Archive, ArchiveRestore, BellRing, CircleCheck, CircleDollarSign, CirclePause, ExternalLink, MoreHorizontal, Pencil, Search, Sparkles, UserMinus, UserPlus } from 'lucide-react'
import { useMemo, useState, type FormEvent } from 'react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem, DropdownMenuRadioGroup, DropdownMenuRadioItem,
  DropdownMenuSeparator, DropdownMenuSub, DropdownMenuSubContent, DropdownMenuSubTrigger, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { toast } from '@/components/ui/toast'
import { requestAdvice } from '@/components/advice'
import { useAccess } from '@/lib/access'
import { refreshSubscriptions, updateSubscription } from '@/lib/data'
import { api, decisions, jsonRequest, type Decision, type Person, type Subscription } from '@/subscriptions'

const reminderChoices = [7, 14, 30, 60, 90]

export const usePeople = (enabled = true) => useQuery({ enabled, queryKey: ['people'], queryFn: () => api<Person[]>('/directory/users'), staleTime: 10 * 60_000 })

async function recordDecision(row: Subscription, decision: Decision) {
  try {
    await api<Subscription>(`/subscriptions/${row.id}/decision`, jsonRequest('POST', { decision, renewal_date: row.renewal_date }))
    refreshSubscriptions()
    toast.add({ title: `Marked ${decisions[decision].toLowerCase()}`, description: row.name, type: 'success' })
  } catch (err) {
    toast.add({ title: 'Decision not saved', description: (err as Error).message, type: 'error' })
  }
}

/** The "⋯" menu at the end of a subscription row. */
export function RowActions({ row, canEdit, onEdit }: { row: Subscription; canEdit: boolean; onEdit: (row: Subscription) => void }) {
  const [dialog, setDialog] = useState<'owner' | 'price' | null>(null)
  const active = row.status === 'active'
  const manage = useAccess().canManage(row)
  return <>
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="ghost" size="icon-sm" aria-label={`Actions for ${row.name}`} />}>
        <MoreHorizontal />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-56">
        <DropdownMenuItem onClick={() => { window.location.hash = `subscriptions/${row.id}` }}><ExternalLink /> Open</DropdownMenuItem>
        {manage && <DropdownMenuItem onClick={() => onEdit(row)}><Pencil /> Edit</DropdownMenuItem>}
        {manage && <>
          <DropdownMenuSeparator />
          <DropdownMenuGroup>
            {canEdit && <>
              <DropdownMenuItem onClick={() => setDialog('owner')}><UserPlus /> {row.owner ? 'Change owner' : 'Assign owner'}</DropdownMenuItem>
              {row.owner && <DropdownMenuItem onClick={() => updateSubscription(row, { owner: null }, 'Owner removed')}><UserMinus /> Remove owner</DropdownMenuItem>}
              <DropdownMenuItem onClick={() => setDialog('price')}><CircleDollarSign /> {row.recurring_amount === null ? 'Set price' : 'Change price'}</DropdownMenuItem>
            </>}
            <DropdownMenuSub>
              <DropdownMenuSubTrigger><BellRing /> Remind me</DropdownMenuSubTrigger>
              <DropdownMenuSubContent>
                <DropdownMenuRadioGroup value={String(row.reminder_days)} onValueChange={value => updateSubscription(row, { reminder_days: Number(value) }, `Reminder set to ${value} days before`)}>
                  {reminderChoices.map(days => <DropdownMenuRadioItem key={days} value={String(days)}>{days} days before</DropdownMenuRadioItem>)}
                </DropdownMenuRadioGroup>
              </DropdownMenuSubContent>
            </DropdownMenuSub>
          </DropdownMenuGroup>
          {active && <DropdownMenuItem onClick={() => void requestAdvice(row)}><Sparkles /> Get advice</DropdownMenuItem>}
          {active && row.renewal_date && <DropdownMenuSub>
            <DropdownMenuSubTrigger><CircleCheck /> Renewal decision</DropdownMenuSubTrigger>
            <DropdownMenuSubContent>
              <DropdownMenuRadioGroup value={row.renewal_decision ?? ''} onValueChange={value => recordDecision(row, value as Decision)}>
                {Object.entries(decisions).map(([value, text]) => <DropdownMenuRadioItem key={value} value={value}>{text}</DropdownMenuRadioItem>)}
              </DropdownMenuRadioGroup>
            </DropdownMenuSubContent>
          </DropdownMenuSub>}
          <DropdownMenuSeparator />
          {canEdit && row.status !== 'archived' && (active
            ? <DropdownMenuItem onClick={() => updateSubscription(row, { status: 'inactive' }, 'Marked inactive')}><CirclePause /> Mark inactive</DropdownMenuItem>
            : <DropdownMenuItem onClick={() => updateSubscription(row, { status: 'active' }, 'Marked active')}><CircleCheck /> Mark active</DropdownMenuItem>)}
          {canEdit && (row.status === 'archived'
            ? <DropdownMenuItem onClick={() => updateSubscription(row, { status: 'active' }, 'Restored')}><ArchiveRestore /> Restore</DropdownMenuItem>
            : <DropdownMenuItem variant="destructive" onClick={() => updateSubscription(row, { status: 'archived' }, 'Archived')}><Archive /> Archive</DropdownMenuItem>)}
        </>}
      </DropdownMenuContent>
    </DropdownMenu>
    {dialog === 'owner' && <OwnerDialog row={row} onClose={() => setDialog(null)} />}
    {dialog === 'price' && <PriceDialog row={row} onClose={() => setDialog(null)} />}
  </>
}

function OwnerDialog({ row, onClose }: { row: Subscription; onClose: () => void }) {
  const { data: people = [], isLoading } = usePeople()
  const [query, setQuery] = useState('')
  const matches = useMemo(() => {
    const term = query.trim().toLowerCase()
    return people.filter(person => !term || [person.display_name, person.email, person.job_title].some(value => value?.toLowerCase().includes(term))).slice(0, 50)
  }, [people, query])
  const choose = async (name: string, subject: string | null = null) => {
    if (await updateSubscription(row, { owner: name, owner_subject: subject }, 'Owner assigned')) onClose()
  }
  return <Dialog open onOpenChange={open => { if (!open) onClose() }}>
    <DialogContent className="sm:max-w-md">
      <DialogHeader><DialogTitle>{row.owner ? 'Change owner' : 'Assign owner'}</DialogTitle><DialogDescription>{row.name}</DialogDescription></DialogHeader>
      <div className="relative"><Search className="absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input autoFocus className="pl-8" placeholder="Search people" value={query} onChange={event => setQuery(event.target.value)} /></div>
      <div className="-mx-1 max-h-72 overflow-y-auto">
        {isLoading && <LinesSkeleton lines={4} />}
        {matches.map(person => <button key={person.id} type="button" onClick={() => choose(person.display_name ?? person.email ?? '', person.id)}
          className="flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left hover:bg-muted">
          <span className="grid size-8 shrink-0 place-items-center rounded-full bg-muted text-xs font-semibold">{initials(person.display_name)}</span>
          <span className="min-w-0"><span className="block truncate text-sm font-medium">{person.display_name}</span>
            <span className="block truncate text-xs text-muted-foreground">{person.job_title ?? person.email}</span></span>
        </button>)}
        {!isLoading && !matches.length && query && <button type="button" onClick={() => choose(query.trim())} className="w-full rounded-lg px-2.5 py-2 text-left text-sm hover:bg-muted">Use “{query.trim()}”</button>}
      </div>
    </DialogContent>
  </Dialog>
}

function PriceDialog({ row, onClose }: { row: Subscription; onClose: () => void }) {
  const [amount, setAmount] = useState(row.recurring_amount === null ? '' : String(row.recurring_amount))
  async function save(event: FormEvent) {
    event.preventDefault()
    if (await updateSubscription(row, { recurring_amount: Number(amount), cost_status: 'confirmed' }, 'Price saved')) onClose()
  }
  return <Dialog open onOpenChange={open => { if (!open) onClose() }}>
    <DialogContent className="sm:max-w-sm">
      <form onSubmit={save} className="grid gap-4">
        <DialogHeader><DialogTitle>{row.pricing_basis === 'per_seat' ? 'Price per seat' : 'Price per cycle'}</DialogTitle>
          <DialogDescription>{row.name} · {row.currency} {row.billing_cycle}</DialogDescription></DialogHeader>
        <Input autoFocus type="number" min="0" step="0.01" required value={amount} onChange={event => setAmount(event.target.value)} />
        <DialogFooter><DialogClose render={<Button variant="outline" type="button" />}>Cancel</DialogClose><Button type="submit">Save</Button></DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
}

export const initials = (name: string | null) => (name ?? '?').split(/\s+/).filter(Boolean).slice(0, 2).map(part => part[0]?.toUpperCase()).join('')
