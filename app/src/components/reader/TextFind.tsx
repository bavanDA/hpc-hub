import { ChevronDown, ChevronUp, X } from 'lucide-react'
import type { ReactNode, RefObject } from 'react'

import { t } from '../../i18n'
import { Tool } from '../pdf/tool'

/** counting: the matches are still being counted, so none so far says nothing; note: a line under the bar. */
export function TextFind({ input, query, hit, onQuery, onStep, onClose, counting = false, note }: {
  input: RefObject<HTMLInputElement | null>
  query: string
  hit: { n: number; total: number }
  onQuery: (q: string) => void
  onStep: (back: boolean) => void
  onClose: () => void
  counting?: boolean
  note?: ReactNode
}) {
  const q = query.trim()
  return (
    <div className="absolute top-2 right-3 z-30 max-w-[calc(100%-24px)] rounded-xl border border-line bg-window p-1 shadow-lg">
      <div className="flex items-center gap-1">
      <input ref={input} value={query} placeholder={t('latex.reader.textFind.find')} aria-label={t('latex.reader.textFind.find')}
        onChange={(e) => onQuery(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') { e.preventDefault(); onStep(e.shiftKey) }
          if (e.key === 'Escape') { e.stopPropagation(); onClose() }
        }}
        className={`h-7 w-44 rounded-md bg-pill px-2 text-sm outline-none focus-visible:ring-2
          focus-visible:ring-inset focus-visible:ring-focus ${q && !hit.total && !counting ? 'ring-2 ring-bad' : ''}`} />
      <span className="min-w-[52px] text-center text-xs tabular-nums text-dim">
        {q ? hit.total ? t('latex.reader.textFind.count', { n: hit.n + 1, total: hit.total })
          : counting ? '' : t('latex.reader.textFind.none') : ''}</span>
      <Tool label={t('latex.reader.textFind.previous')} onClick={() => onStep(true)}><ChevronUp size={16} /></Tool>
      <Tool label={t('latex.reader.textFind.next')} onClick={() => onStep(false)}><ChevronDown size={16} /></Tool>
      <Tool label={t('common.close')} onClick={onClose}><X size={16} /></Tool>
      </div>
      {note}
    </div>
  )
}
