import { useEffect, useRef, type ReactNode, type RefObject } from 'react'

import { useMenuFocus } from '../ui/menuFocus'
import { OnTop } from '../ui/OnTop'

/** opener: what holds the button it belongs to; a menu of the place clicked (the terminal's) has none. */
export function Popover({ x, y, onClose, opener, children }: { x: number; y: number; onClose: () => void
  opener?: RefObject<HTMLElement | null>; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  useMenuFocus(true, ref, onClose, opener)
  useEffect(() => {
    const away = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && onClose()
    const key = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('mousedown', away)
    window.addEventListener('keydown', key)
    return () => { window.removeEventListener('mousedown', away); window.removeEventListener('keydown', key) }
  }, [onClose])
  // Keep it inside the window
  const left = Math.min(x, window.innerWidth - 230)
  const top = Math.min(y, window.innerHeight - 200)
  return (
    <OnTop>
      <div ref={ref} style={{ left, top }}
        className="menu-in fixed z-30 flex min-w-[200px] flex-col rounded-lg bg-raised py-1 shadow-[var(--shadow-menu)]">
        {children}
      </div>
    </OnTop>
  )
}
