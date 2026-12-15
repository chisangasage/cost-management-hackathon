import { Skeleton } from '@/components/ui/skeleton'

const bar = 'bg-[var(--line)]/70'

/** Rows of a table while it loads. */
export function TableSkeleton({ rows = 6, columns = 5 }: { rows?: number; columns?: number }) {
  return <div className="grid gap-0" role="status" aria-label="Loading">
    {Array.from({ length: rows }, (_, row) => <div key={row} className="flex items-center gap-6 border-b border-[var(--line)] px-[19px] py-3.5">
      <div className="grid flex-[2] gap-1.5"><Skeleton className={`h-3.5 w-3/5 ${bar}`} /><Skeleton className={`h-2.5 w-1/4 ${bar}`} /></div>
      {Array.from({ length: columns - 1 }, (_, column) => <Skeleton key={column} className={`h-3 flex-1 ${bar}`} />)}
    </div>)}
  </div>
}

/** The page shape (title, figures, a table) while the workspace loads. */
export function PageSkeleton() {
  return <div className="grid gap-6 pt-2" role="status" aria-label="Loading">
    <div className="grid gap-3"><Skeleton className={`h-10 w-64 ${bar}`} /><Skeleton className={`h-4 w-96 max-w-full ${bar}`} /></div>
    <div className="grid grid-cols-3 gap-4">{[0, 1, 2].map(item => <div key={item} className="panel grid gap-3 p-5">
      <Skeleton className={`h-2.5 w-24 ${bar}`} /><Skeleton className={`h-7 w-32 ${bar}`} /></div>)}</div>
    <div className="panel"><TableSkeleton /></div>
  </div>
}

/** Ask's greeting and input while the chat code loads. */
export function ChatSkeleton() {
  return <div className="ask-home" role="status" aria-label="Loading">
    <Skeleton className={`h-10 w-72 ${bar}`} />
    <Skeleton className={`h-24 w-[min(720px,100%)] rounded-[18px] ${bar}`} />
  </div>
}

/** A few short lines, for lists inside menus and panels. */
export function LinesSkeleton({ lines = 3 }: { lines?: number }) {
  return <div className="grid gap-2.5 p-3" role="status" aria-label="Loading">
    {Array.from({ length: lines }, (_, line) => <Skeleton key={line} className={`h-3.5 ${bar}`} style={{ width: `${80 - line * 15}%` }} />)}
  </div>
}
