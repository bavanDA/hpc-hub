import type { Tab } from './tabs'
import { changed, getTab } from './tabStore'

let made = 0

/** Adds a bar to the tab; answers its id. */
export function banner(tab: Tab, text: string, button?: string, action?: () => void, meta?: string): string {
  const id = `${Date.now()}-${made++}`
  tab.banners = [...tab.banners, { id, text, ...(meta ? { meta } : {}), button, action }]
  changed()
  return id
}

/** Puts a bar in the place of the bar with that id, or adds it when that one is gone (closed); answers its id. */
export function replaceBanner(tab: Tab, old: string, text: string, button?: string, action?: () => void, meta?: string): string {
  if (!tab.banners.some((b) => b.id === old)) return banner(tab, text, button, action, meta)
  const id = `${Date.now()}-${made++}`
  tab.banners = tab.banners.map((b) => (b.id === old ? { id, text, ...(meta ? { meta } : {}), button, action } : b))
  changed()
  return id
}

export function addBanner(key: string, text: string, button?: string, action?: () => void) {
  const tab = getTab(key)
  if (tab) banner(tab, text, button, action)
}

export function dismiss(tab: Tab, id: string) {
  tab.banners = tab.banners.filter((b) => b.id !== id)
  changed()
}
