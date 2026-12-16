import { useState } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'

const rowsPerPage = 10

type PageControls = { page: number; pageCount: number; total: number; onChange: (page: number) => void }

export function useTablePages<T>(rows: T[]) {
  const [requestedPage, setPage] = useState(1)
  const pageCount = Math.max(1, Math.ceil(rows.length / rowsPerPage))
  const page = Math.min(requestedPage, pageCount)
  return {
    rows: rows.slice((page - 1) * rowsPerPage, page * rowsPerPage),
    reset: () => setPage(1),
    controls: { page, pageCount, total: rows.length, onChange: setPage },
  }
}

export function TablePagination({ page, pageCount, total, onChange }: PageControls) {
  if (!total) return null
  return <nav className="table-pagination" aria-label="Table pages">
    <span role="status">{(page - 1) * rowsPerPage + 1}–{Math.min(page * rowsPerPage, total)} of {total}</span>
    {pageCount > 1 && <>
      <button className="icon-button" type="button" onClick={() => onChange(page - 1)} disabled={page === 1} aria-label="Previous page">
        <ChevronLeft size={16} aria-hidden="true" />
      </button>
      <label>Page <select aria-label="Page number" value={page} onChange={event => onChange(Number(event.target.value))}>
        {Array.from({ length: pageCount }, (_, index) => <option key={index + 1} value={index + 1}>{index + 1}</option>)}
      </select></label>
      <button className="icon-button" type="button" onClick={() => onChange(page + 1)} disabled={page === pageCount} aria-label="Next page">
        <ChevronRight size={16} aria-hidden="true" />
      </button>
    </>}
  </nav>
}
