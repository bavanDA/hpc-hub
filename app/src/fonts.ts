// The window's text size, and the font of terminals and code (2026-12-12: "the user must be able to change the fonts
// size of settings and tab text and also change the fonts in terminal or code"). Settings > General > Text, and
// Settings > Terminals and chats > Fonts.
//
// The window's text follows the type scale of index.css, every size times --text-scale. Terminals are told (onFonts:
// tabStore.ts gives each one the family and size). The code editors read --font-mono and --code-size (code/theme.ts,
// code/Diff.tsx, latex/editor/look.ts), as does everything in the font-mono class. Kept by the backend (app.toml);
// mirrored in storage for the first paint of the next start and for a tab's own window, as the theme is (theme.ts).
export type TextSize = 'small' | 'normal' | 'large' | 'larger'
export const TEXT_SIZES: readonly TextSize[] = ['small', 'normal', 'large', 'larger']
export const TEXT_SCALE: Record<TextSize, number> = { small: 0.9, normal: 1, large: 1.15, larger: 1.3 }

export type Fonts = { text_size: TextSize; mono_font: string; terminal_font_size: number; code_font_size: number }
export const USUAL: Fonts = { text_size: 'normal', mono_font: '', terminal_font_size: 14, code_font_size: 13 }
/** The sizes Settings offers; app.toml may hold any from MIN to MAX. */
export const FONT_SIZES: readonly number[] = [10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 22, 24]
export const MIN_SIZE = 8
export const MAX_SIZE = 40

/** HPC Hub's own font for terminals and code: the first of these the computer has. */
export const OWN_MONO = '"Adwaita Mono", "JetBrains Mono", "Cascadia Code", ui-monospace, "SF Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace'

/** Fixed-width fonts a computer may have; Settings offers the ones found (installedFonts). */
export const MONO_FONTS: readonly string[] = ['Adwaita Mono', 'Cascadia Code', 'Cascadia Mono', 'Consolas', 'Courier New',
  'DejaVu Sans Mono', 'Fira Code', 'Fira Mono', 'Hack', 'IBM Plex Mono', 'Inconsolata', 'Iosevka', 'JetBrains Mono',
  'Liberation Mono', 'Lucida Console', 'Menlo', 'Monaco', 'Noto Sans Mono', 'Roboto Mono', 'SF Mono', 'Source Code Pro',
  'Ubuntu Mono', 'Victor Mono']

const KEY = 'hpchub-fonts'
const listeners = new Set<() => void>()
let current: Fonts = saved()

/** What the app accepts of a choice: a size name it knows, sizes whole and within range, a family name alone. */
export function clean(p: Partial<Fonts>): Fonts {
  const size = (v: unknown, usual: number) => {
    const n = Math.round(Number(v))
    return Number.isFinite(n) && n >= MIN_SIZE && n <= MAX_SIZE ? n : usual
  }
  return {
    text_size: TEXT_SIZES.includes(p.text_size as TextSize) ? p.text_size as TextSize : USUAL.text_size,
    mono_font: typeof p.mono_font === 'string' ? p.mono_font.trim().replace(/^["']|["']$/g, '').slice(0, 80) : '',
    terminal_font_size: size(p.terminal_font_size, USUAL.terminal_font_size),
    code_font_size: size(p.code_font_size, USUAL.code_font_size),
  }
}

function saved(): Fonts {
  try {
    const raw = localStorage.getItem(KEY)
    return clean(raw ? JSON.parse(raw) as Partial<Fonts> : {})
  } catch {  // quiet: storage blocked or odd: the usual fonts until the backend says
    return clean({})
  }
}

/** The CSS family list for a font: the one chosen first, HPC Hub's own after it (a font that is not there falls
 * through to them). */
export const monoFamily = (font: string = current.mono_font): string => font ? `"${font.replace(/"/g, '')}", ${OWN_MONO}` : OWN_MONO
export const getFonts = (): Fonts => current
export const terminalSize = () => current.terminal_font_size

/** fn runs whenever the fonts change (terminals already open take the new family and size). */
export function onFonts(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

function paint() {
  if (typeof document === 'undefined') return  // the tests that import the tab store run without a browser
  const root = document.documentElement
  root.style.setProperty('--text-scale', String(TEXT_SCALE[current.text_size]))
  if (current.text_size === 'normal') delete root.dataset.text
  else root.dataset.text = current.text_size
  root.style.setProperty('--font-mono', monoFamily())
  root.style.setProperty('--code-size', `${current.code_font_size}px`)
  listeners.forEach((fn) => fn())
}

function show(p: Partial<Fonts>) {
  current = clean({ ...current, ...p })
  paint()
}

/** The fonts chosen (Settings) or read from the backend at start. */
export function setFonts(p: Partial<Fonts>) {
  show(p)
  try {
    localStorage.setItem(KEY, JSON.stringify(current))
  } catch {  // quiet: remembered by the backend anyway (app.toml), only the first paint of the next start may differ
  }
}

/** This window follows the fonts picked in another window of the app (a tab's own window has no Settings). Shown,
 * never written back, as followAppearance (theme.ts). Answers how to stop. */
export function followFonts(): () => void {
  const on = (e: StorageEvent) => {
    if (e.key !== KEY || !e.newValue) return
    try {
      show(JSON.parse(e.newValue) as Partial<Fonts>)
    } catch {  // quiet: not this app's writing; the backend's answer at the next start wins anyway
    }
  }
  window.addEventListener('storage', on)
  return () => window.removeEventListener('storage', on)
}

/** Whether a font is on this computer: text measured in it is not the width it has in the browser's fallback fonts
 * (a font that is not there is drawn in the fallback, so the widths are the same). */
export function differs(width: (font: string) => number, family: string): boolean {
  return ['monospace', 'serif', 'sans-serif'].some((base) => width(`"${family}", ${base}`) !== width(base))
}

/** The fixed-width fonts of MONO_FONTS found on this computer. */
export function installedFonts(): string[] {
  const ctx = document.createElement('canvas').getContext('2d')
  if (!ctx) return []
  const width = (font: string) => { ctx.font = `72px ${font}`; return ctx.measureText('mmmmmmmmmmlli0O1 @W').width }
  return MONO_FONTS.filter((f) => differs(width, f))
}

paint()
