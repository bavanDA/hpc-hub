import type { LucideIcon } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { Tick } from '../jobs/Tick'

export type PickItem = { key: string; title: string; always?: boolean }

/** An icon button that opens a list of tick boxes, the hidden ones unticked (jobs/ColumnsMenu: the table's
 * columns; usage/LoadTab: the queues). An item that always shows has its box ticked and fixed. Closes on a click outside or
 * Escape. (2026-12-12: "we should be able to control what columns are shown, like checkbox") */
export function PickMenu({ icon: Icon, label, note, items, hidden, onToggle }: {
  icon: LucideIcon; label: string; note: string; items: PickItem[]; hidden: Set<string>; onToggle: (key: string) => void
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
  const some = items.some((i) => hidden.has(i.key))
  return (
    <div ref={box} className="relative shrink-0">
      <button type="button" aria-label={label} title={label} aria-expanded={open} aria-haspopup="true"
        onClick={() => setOpen(!open)}
        className={`grid size-9 place-items-center rounded-md transition-colors duration-90 hover:bg-hover hover:text-text
          active:bg-pressed ${open || some ? 'text-text' : 'text-dim'}`}>
        <Icon size={16} />
      </button>
      {open && (
        <div role="group" aria-label={label}
          className="menu-in absolute right-0 z-30 mt-1 min-w-[220px] rounded-lg bg-raised py-1 shadow-[var(--shadow-menu)]">
          <p className="px-3 pt-1 pb-1.5 text-xs font-semibold text-dim">{note}</p>
          {items.map((i) => (
            <label key={i.key} className={`flex h-9 items-center gap-3 px-3 hover:bg-hover ${i.always ? 'text-dim' : ''}`}>
              {i.always
                ? <input type="checkbox" checked disabled aria-label={i.title}
                  className="size-4 accent-[var(--color-accent)] align-middle [@media(hover:none)]:size-6" />
                : <Tick label={i.title} checked={!hidden.has(i.key)} onChange={() => onToggle(i.key)} />}
              <span className="whitespace-nowrap">{i.title}</span>
            </label>
          ))}
        </div>
      )}
    </div>
  )
}
