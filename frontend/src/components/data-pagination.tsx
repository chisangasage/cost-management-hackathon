import { useEffect, useState } from 'react'
import { Pagination, PaginationContent, PaginationEllipsis, PaginationItem, PaginationLink, PaginationNext, PaginationPrevious } from '@/components/ui/pagination'

export function usePaged<T>(rows: T[], size = 10) {
  const [page, setPage] = useState(1)
  const pageCount = Math.max(1, Math.ceil(rows.length / size))
  useEffect(() => { if (page > pageCount) setPage(pageCount) }, [page, pageCount])
  return { page, setPage, pageCount, pageRows: rows.slice((page - 1) * size, page * size), total: rows.length }
}

function pages(page: number, count: number): (number | 'gap')[] {
  if (count <= 7) return Array.from({ length: count }, (_, index) => index + 1)
  const middle = [page - 1, page, page + 1].filter(value => value > 1 && value < count)
  return [1, ...(middle[0] > 2 ? ['gap' as const] : []), ...middle, ...(middle.at(-1)! < count - 1 ? ['gap' as const] : []), count]
}

export function DataPagination({ page, pageCount, setPage }: { page: number; pageCount: number; setPage: (page: number) => void }) {
  if (pageCount <= 1) return null
  const go = (next: number) => (event: React.MouseEvent) => { event.preventDefault(); setPage(Math.min(Math.max(next, 1), pageCount)) }
  return <Pagination className="py-3">
    <PaginationContent>
      <PaginationItem><PaginationPrevious href="#" onClick={go(page - 1)} aria-disabled={page === 1} /></PaginationItem>
      {pages(page, pageCount).map((value, index) => <PaginationItem key={`${value}-${index}`}>
        {value === 'gap' ? <PaginationEllipsis /> : <PaginationLink href="#" isActive={value === page} onClick={go(value)}>{value}</PaginationLink>}
      </PaginationItem>)}
      <PaginationItem><PaginationNext href="#" onClick={go(page + 1)} aria-disabled={page === pageCount} /></PaginationItem>
    </PaginationContent>
  </Pagination>
}
