import { Info } from 'lucide-react'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'

/** A small (i) that explains a term on hover or focus. */
export function InfoTip({ children, label = 'More info' }: { children: React.ReactNode; label?: string }) {
  return <Tooltip>
    <TooltipTrigger render={<button type="button" className="info-tip" aria-label={label} />}><Info size={13} /></TooltipTrigger>
    <TooltipContent className="max-w-64 text-left">{children}</TooltipContent>
  </Tooltip>
}
