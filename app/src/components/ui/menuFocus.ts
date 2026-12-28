// The focus of a menu that is put at the top of the page (OnTop). It stands last in the page there, so Tab would not
// go from its button into it: the focus goes to its first item, and back to where it was as the menu closes.
import { useEffectEvent, useLayoutEffect, type RefObject } from 'react'

const ITEMS = 'button:not(:disabled), input:not(:disabled)'
type Scrolls = { addEventListener: typeof window.addEventListener; removeEventListener: typeof window.removeEventListener }

/** Takes the focus into menu until the returned function is called. opener: the menu's button; without one the focus
 * goes back to what had it. close: Tab past either end, or a scroll that moves the button away from its menu. */
export function holdFocus(menu: HTMLElement, opener: HTMLElement | null, close: () => void, page: Scrolls = window) {
  const doc = menu.ownerDocument
  const back = opener ?? (doc.activeElement as HTMLElement | null)
  menu.querySelector<HTMLElement>(ITEMS)?.focus({ preventScroll: true })
  const key = (e: KeyboardEvent) => {
    if (e.key !== 'Tab') return
    const items = menu.querySelectorAll<HTMLElement>(ITEMS)
    if (doc.activeElement !== items[e.shiftKey ? 0 : items.length - 1]) return
    e.preventDefault()
    close()
  }
  const scroll = (e: Event) => { if (opener && (e.target as Node).contains(opener)) close() }
  menu.addEventListener('keydown', key)
  page.addEventListener('scroll', scroll, true)
  return () => {
    menu.removeEventListener('keydown', key)
    page.removeEventListener('scroll', scroll, true)
    // something else has it already (a question the item opened, the terminal after Paste): left there
    const now = doc.activeElement
    if (!now || now === doc.body || menu.contains(now)) back?.focus({ preventScroll: true })
  }
}

/** opener: the button, or what holds it. */
export function useMenuFocus(open: boolean, menu: RefObject<HTMLElement | null>, onClose: () => void,
  opener?: RefObject<HTMLElement | null>) {
  const close = useEffectEvent(onClose)
  useLayoutEffect(() => {
    if (!open || !menu.current) return
    const at = opener?.current ?? null
    return holdFocus(menu.current, at?.closest('button') ?? at?.querySelector('button') ?? null, () => close())
  }, [open, menu, opener])
}
