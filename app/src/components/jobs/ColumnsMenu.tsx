import { Columns3 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { t } from '../../i18n'
import { COLUMNS } from './columns'
import type { SortKey } from './format'
import { ALWAYS } from './shownColumns'
import { Tick } from './Tick'

/** Columns, in the Jobs filter bar: a tick box per column the view can show, the hidden ones unticked. The name's
 * box is ticked and cannot be changed: a row with no name is nothing to look at. (2026-12-12: "we should be able to
 * control what columns are shown, like checkbox") The User column is only in the views that list other people's
 * jobs (JobTable), so My jobs offers no box for it: a box that changes nothing is a puzzle (2026-12-12, tried). */
export function ColumnsMenu({ hidden, showUser, onToggle }: {
  hidden: Set<SortKey>; showUser: boolean; onToggle: (key: SortKey) => void
}) {
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => !box.current?.contains(e.target as Node) && setOpen(false)
    const key = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false)
    window.addEventListener('mousedown', away)
    window.addEventListener('keydown', key)
    return () => {
      window.removeEventListener('mousedown', away)
      window.removeEventListener('keydown', key)
    }
  }, [open])
  const label = t('clusters.jobs.page.columns')
  return (
    <div ref={box} className="relative shrink-0">
      <button type="button" aria-label={label} title={label} aria-expanded={open} aria-haspopup="true"
        onClick={() => setOpen(!open)}
        className={`grid size-9 place-items-center rounded-md transition-colors duration-90 hover:bg-hover hover:text-text
          active:bg-pressed ${open || hidden.size ? 'text-text' : 'text-dim'}`}>
        <Columns3 size={16} />
      </button>
      {open && (
        <div role="group" aria-label={label}
          className="menu-in absolute right-0 z-30 mt-1 min-w-[220px] rounded-lg bg-raised py-1 shadow-[var(--shadow-menu)]">
          <p className="px-3 pt-1 pb-1.5 text-xs font-semibold text-dim">{t('clusters.jobs.page.columnsNote')}</p>
          {COLUMNS.filter((c) => c.key !== 'user' || showUser).map((c) => {
            const always = c.key === ALWAYS
            return (
              <label key={c.key} className={`flex h-9 items-center gap-3 px-3 hover:bg-hover ${always ? 'text-dim' : ''}`}>
                {always
                  ? <input type="checkbox" checked disabled aria-label={t(c.title)}
                    className="size-4 accent-[var(--color-accent)] align-middle [@media(hover:none)]:size-6" />
                  : <Tick label={t(c.title)} checked={!hidden.has(c.key)} onChange={() => onToggle(c.key)} />}
                <span className="whitespace-nowrap">{t(c.title)}</span>
              </label>
            )
          })}
        </div>
      )}
    </div>
  )
}
