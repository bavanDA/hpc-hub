// A tab's one "Web page" bar: the page the agent most recently wrote or named (2026-12-02 owner: the bar said
// big_datasets.html while Claude's reply said it had just updated trees.html, "please put the updated file in here").
// A newer page takes the bar's place; a page named again later brings the bar back, also after you closed it. What
// counts as named again: a new Write or Edit of the page, or a new reply naming it, in the Chat view's reading of the
// agent's own file (chatPages in scanLinks.ts); in the plain terminal, a line naming it that is new on screen
// (freshLines). Text that only stays on screen, scanned again every 700 ms, never brings a closed bar back.
import { t } from '../../i18n'
import type { ChatEvent } from '../chat/model'
import type { Tab } from './tabs'

/** Format a page's last-updated timestamp for the top bar: time with seconds if today, else short date + time. */
export function formatUpdated(ms: number, now = Date.now()): string {
  const d = new Date(ms)
  const ref = new Date(now)
  const sameDay = d.getFullYear() === ref.getFullYear() && d.getMonth() === ref.getMonth() && d.getDate() === ref.getDate()
  const time = sameDay
    ? d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit', second: '2-digit' })
    : d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
  return t('terminals.links.pageUpdated', { time })
}

export const isPage = (path: string) => /\.html?$/i.test(path.trim())

// The agents' file writes, as the Chat view's readers name them (Claude's, Antigravity's, Cursor's; ChatGPT's Patch)
const WRITES = new Set(['Write', 'Edit', 'MultiEdit', 'NotebookEdit', 'Patch'])

/** The .html page a tool call wrote or changed, or ''. Deleting one names nothing to open. */
export function writtenPage(e: ChatEvent): string {
  if (e.kind !== 'tool' || !WRITES.has(e.name)) return ''
  if (e.name === 'Patch' && e.input.change === 'delete') return ''
  const moved = typeof e.input.move_path === 'string' ? e.input.move_path : ''
  const path = moved || [e.input.file_path, e.input.path, e.input.notebook_path].find((p) => typeof p === 'string')
  return typeof path === 'string' && isPage(path) ? path.trim() : ''
}

/** The events of a read the view hadn't seen before, in order (by id: a read after a reset gives old ones again). */
export function freshEvents(before: ChatEvent[], after: ChatEvent[]): ChatEvent[] {
  const had = new Set(before.map((e) => e.id))
  return after.filter((e) => !had.has(e.id))
}

// What a Chat view read brings goes to scanLinks.ts chatPages, which registers itself here: the chat's code stays
// free of the terminal's (opening files, the window)
let onChat: ((tab: Tab, events: ChatEvent[], cwd?: string) => void) | null = null
export const listenToChats = (fn: (tab: Tab, events: ChatEvent[], cwd?: string) => void) => { onChat = fn }

/** A Chat view read: its new events may write or name a page (the bar). */
export function chatRead(tab: Tab, before: ChatEvent[], after: ChatEvent[], cwd?: string) {
  const fresh = freshEvents(before, after)
  if (fresh.length) onChat?.(tab, fresh, cwd)
}

const MAY_NAME_PAGE = /\.html?\b/i
// An agent's card for only looking at files ("⏺ Read(a.html)", "└ Read a.html", "Searched ..."): not a page it made
const LOOKED = /^[^\p{L}\p{N}]*(Read|Reading|Search|Searched|Searching|Grep|Glob|List|Listed|Explored)\b/u

/** The plain terminal's rule for a page named again: a line that names a page counts as new when the screen shows it
 * more times than at the last look. The terminal is scanned again 700 ms after any output, mostly with the same
 * lines on screen (a spinner turning, a clock): those lines are not new. A second identical "Update(a.html)" line
 * below the first is (the count grew). Lines compare trimmed, so a TUI redrawing the same text in a new spot is not
 * new either. An agent only reading a page doesn't count. Answers the new lines, top to bottom, and the counts to
 * keep for the next look. */
export function freshLines(before: Map<string, number> | undefined, text: string):
  { fresh: string[]; counts: Map<string, number> } {
  const counts = new Map<string, number>()
  const fresh: string[] = []
  for (const raw of text.split('\n')) {
    const line = raw.trim()
    if (!line || !MAY_NAME_PAGE.test(line) || LOOKED.test(line)) continue
    const n = (counts.get(line) ?? 0) + 1
    counts.set(line, n)
    if (n > (before?.get(line) ?? 0)) fresh.push(line)
  }
  return { fresh, counts }
}

const nameOf = (path: string) => path.split('/').pop() ?? path

/** Of the pages found on screen, the one named on the lowest new line (the newest), or ''. A long path the screen
 * wrapped still ends its line with the page's file name. */
export function newestNamed(pages: string[], fresh: string[]): string {
  for (let i = fresh.length - 1; i >= 0; i--) {
    const on = pages.filter((p) => fresh[i].includes(nameOf(p)))
    if (on.length) return on.reduce((a, b) => (fresh[i].lastIndexOf(nameOf(b)) > fresh[i].lastIndexOf(nameOf(a)) ? b : a))
  }
  return ''
}
