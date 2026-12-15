export type Appearance = 'system' | 'light' | 'dark' | 'charcoal' | 'daylight' | 'frost' | 'dusk' | 'sand'

/** Every choice and the colors of its preview: window, sidebar, line, text, button. Its name and line in Settings
 * are app.settings.themes.<id> and <id>Note in the words file. */
export const THEMES: { id: Appearance; base: 'light' | 'dark' | '';
  sample: [string, string, string, string, string] }[] = [
  { id: 'system', base: '',
    sample: ['#ffffff', '#f4f4f4', '#e6e6e6', '#0a0a0a', '#0a0a0a'] },
  { id: 'light', base: 'light',
    sample: ['#ffffff', '#f4f4f4', '#e6e6e6', '#0a0a0a', '#0a0a0a'] },
  { id: 'dark', base: 'dark',
    sample: ['#1c1c1f', '#252529', '#333338', '#f2f2f4', '#f2f2f4'] },
  { id: 'charcoal', base: 'dark',
    sample: ['#1f1f1f', '#181818', '#2b2b2b', '#cccccc', '#0078d4'] },
  { id: 'daylight', base: 'light',
    sample: ['#ffffff', '#f3f3f3', '#e5e5e5', '#3b3b3b', '#005fb8'] },
  { id: 'frost', base: 'dark',
    sample: ['#2e3440', '#3b4252', '#434c5e', '#d8dee9', '#82b7c6'] },
  { id: 'dusk', base: 'dark',
    sample: ['#242936', '#1f2430', '#343a48', '#cccac2', '#ffcc66'] },
  { id: 'sand', base: 'light',
    sample: ['#fdf6e3', '#eee8d5', '#ddd6c1', '#073642', '#ac9d57'] },
]

const CHOSEN: string[] = THEMES.filter((t) => t.base).map((t) => t.id)
const baseOf = (a: Appearance) => THEMES.find((t) => t.id === a)?.base || ''


const KEY = 'hpchub-appearance'
const media = window.matchMedia('(prefers-color-scheme: dark)')
const listeners = new Set<() => void>()
let current: Appearance = saved()

function saved(): Appearance {
  try {
    const a = localStorage.getItem(KEY)
    return a && CHOSEN.includes(a) ? (a as Appearance) : 'system'
  } catch {  // quiet: storage blocked: follow the computer
    return 'system'
  }
}

export const isDark = () => document.documentElement.dataset.theme === 'dark'

/** fn runs whenever the app turns light or dark (terminals repaint their colors). */
export function onThemeChange(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

function paint() {
  const base = baseOf(current)
  const next = base === 'dark' || (!base && media.matches) ? 'dark' : 'light'
  const root = document.documentElement
  if (current !== 'light' && current !== 'dark' && base) root.dataset.tint = current
  else delete root.dataset.tint
  if (root.dataset.theme === next) return
  root.dataset.theme = next
  listeners.forEach((fn) => fn())
}

/** The window's own title bar and menus too, in the desktop app; nothing to do in a plain browser. */
async function windowTheme(a: Appearance) {
  if (!('__TAURI_INTERNALS__' in window)) return
  try {
    const { getCurrentWindow } = await import('@tauri-apps/api/window')
    await getCurrentWindow().setTheme(baseOf(a) || null)
  } catch {  // quiet: the phone has no window theme; the page colors are what matter
  }
}

const picked = new Set<() => void>()
/** The theme picked (Settings, or the app menu's View > Theme); fn runs whenever another is picked. */
export const getAppearance = () => current
export function onAppearance(fn: () => void): () => void {
  picked.add(fn)
  return () => { picked.delete(fn) }
}

function show(a: Appearance) {
  current = CHOSEN.includes(a) ? a : 'system'
  picked.forEach((fn) => fn())
  paint()
  void windowTheme(current)
}

export function setAppearance(a: Appearance) {
  show(a)
  try {
    localStorage.setItem(KEY, current)
  } catch {  // quiet: remembered by the backend anyway (app.toml), only the first paint of the next start may differ
  }
}

/** This window follows the theme picked in another window of the app (a tab's own window has no Settings; the main
 * window writes its pick to storage, which the windows share, and storage tells the others). Shown, never written
 * back: two windows writing what they heard would tell each other old picks in turn. Answers how to stop. */
export function followAppearance(): () => void {
  const on = (e: StorageEvent) => {
    if (e.key === KEY && e.newValue && e.newValue !== current) show(e.newValue as Appearance)
  }
  window.addEventListener('storage', on)
  return () => window.removeEventListener('storage', on)
}

media.addEventListener('change', paint)
paint()
