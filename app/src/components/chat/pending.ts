// Your message in the chat the moment you send it. It showed only once Claude wrote it to its file and the next read
// brought it, seconds later, so sending looked like nothing happened (2026-11-24 report: "when I send msg in claude
// chat, it doesn't look real"). Until Claude's file has it, a dimmed copy stands at the end of the chat.
import { t } from '../../i18n'
import { isCommand, type Item } from './model'

export const QUEUED_MS = 4_000  // not in Claude's file yet after this while Claude works: it waits its turn
export const PENDING_MS = 10 * 60_000  // long after: Claude never took it (it is in its box or the terminal by then)

/** before: how many messages of yours with this text Claude's file had when you sent it; one more is this one.
 * mine: how many messages of yours it had then, of any text. back: its session ended first, so it is in your box again. */
export type Pending = { id: string; text: string; at: number; before: number; mine?: number; back?: boolean
  after?: string  // your last message before it in the file ('' none), for a window that holds more or less of the chat
  alike?: number  // how many with its text were still on their way ahead of it
  win?: string }  // the window it was sent from (HERE)

export const HERE = Math.random().toString(36).slice(2)  // this window, among those that show the same chats

export const STRAY_MAX = 12  // characters at most that were in the agent's box before your message (stray keys)

const flat = (s: string) => s.replace(/\s+/g, ' ').trim()

/** Shown at once as yours: not a / command (it shows as a command) or a ! shell line (as its output). */
export const pends = (text: string) => !!flat(text) && !isCommand(text) && !flat(text).startsWith('!')

// how the reader ends a text too long to send whole (chat_view.py shrink)
const CUT = /\n\[(\d+) more characters\]$/

/** Is this message in the file yours, whole or cut? A long one was cut there and stood under itself as "Sending…". */
function same(inFile: string, text: string): boolean {
  if (flat(inFile) === flat(text)) return true
  const cut = CUT.exec(inFile)
  if (!cut) return false
  const start = flat(inFile.slice(0, cut.index))
  return !!start && flat(text).startsWith(start) && text.trim().length >= cut.index
}

const yours = (items: Item[], text: string) => items.filter((i) => i.kind === 'user' && same(i.text, text))
const all = (items: Item[]) => items.filter((i): i is Item & { kind: 'user' } => i.kind === 'user')

/** How many of yours this view holds from before p: with its text (and those ahead of it), and of any. Its own counts are
 * right only for the window that sent it, and only until earlier messages are read back above. */
function start(items: Item[], p: Pending): Pick<Pending, 'before' | 'mine'> {
  if (p.after === undefined) return p
  const own = all(items), at = own.findIndex((i) => i.id === p.after)
  if (at < 0 && p.win === HERE) return p
  return { before: yours(own.slice(0, at + 1), p.text).length + (p.alike ?? 0), mine: at + 1 }
}

/** A message of yours Claude's file got after you sent this one, with a few characters in front of it that were in
 * its box (2026-12-13 report: "ثا" typed there on a Persian keyboard; the dimmed copy stayed, "Sending…"). */
function withStray(items: Item[], p: Pending, taken: Set<string>): Item | undefined {
  if (p.mine === undefined) return undefined
  const want = flat(p.text)
  return all(items).slice(p.mine).find((i) => {
    const got = flat(i.text)
    return !taken.has(i.id) && got.endsWith(want) && got.length > want.length && got.length - want.length <= STRAY_MAX
  })
}

const rows = (s: string) => s.split('\n').map(flat).filter(Boolean).join('\n')

/** The ids of those that waited and came in as one message, each in rows of its own: when you stop Codex, it takes
 * what waits so. Two or more in the order you sent them must be all of a message the file got after the last of them
 * was sent. That message is added to taken and took. */
function joined(waiting: Pending[], items: Item[], taken: Set<string>, took: string[]): Set<string> {
  const mine = all(items), ids = new Set<string>()
  for (let from = 0; from < waiting.length - 1; from++) {
    for (let to = waiting.length; to > from + 1; to--) {
      const run = waiting.slice(from, to), since = run[run.length - 1].mine
      const text = rows(run.map((p) => p.text).join('\n'))
      const as = since === undefined ? undefined : mine.slice(since).find((i) => !taken.has(i.id) && rows(i.text) === text)
      if (!as) continue
      taken.add(as.id)
      took.push(as.id)
      for (const p of run) ids.add(p.id)
      from = to - 1
      break
    }
  }
  return ids
}

/** What is still on its way, and which messages in Claude's file took a dimmed copy's place (they come in without a
 * second rise). It goes when Claude's file has one more message of yours with its text than when you sent it, when
 * Claude gave it back unsent (given: what sits in Claude's box), when it came in as one with others (joined), or
 * after PENDING_MS. */
export function settle(waiting: Pending[], items: Item[], given: string, now: number): { left: Pending[]; took: string[] } {
  const left: Pending[] = [], took: string[] = []
  const here = waiting.map((p) => ({ ...p, ...start(items, p) }))  // each counted in what this window holds
  const own = here.map((p) => yours(items, p.text)[p.before]?.id)
  const taken = new Set(own.filter((id) => id !== undefined))
  // before stray characters are looked for: a short one ahead of the last would pass for them
  const inOne = joined(here.filter((_, i) => !own[i]), items, taken, took)
  waiting.forEach((p, i) => {
    if (own[i]) { took.push(own[i]); return }
    if (inOne.has(p.id)) return
    const stray = withStray(items, here[i], taken)
    if (stray) { taken.add(stray.id); took.push(stray.id) }
    else if (given.trim() && flat(given) === flat(p.text)) { /* back in Claude's box: the note above yours says so */ }
    else if (now - p.at <= PENDING_MS) left.push(p)
  })
  return { left, took }
}

/** A message just sent. Two the same, one after the other, wait for two in Claude's file. */
export function pend(text: string, items: Item[], waiting: Pending[], at: number, id: string): Pending {
  const alike = settle(waiting, items, '', at).left.filter((p) => flat(p.text) === flat(text)).length
  const own = all(items)
  return { id, text, at, before: yours(items, text).length + alike, mine: own.length, after: own.at(-1)?.id ?? '', alike, win: HERE }
}

/** Is this whole message in the text already: all of it, or a block of its own between empty lines? A message only
 * inside another one ("deploy" in "Do not deploy yet") is not. */
function holds(text: string, message: string): boolean {
  const block = (s: string) => `\n\n${s.trim()}\n\n`
  return flat(text) === flat(message) || block(text).includes(block(message))
}

/** Your message box once the chat is over, with the messages the agent never took back in it (after what you were
 * typing, each once), so they are there to send when the chat is open again. */
export function unsentInto(draft: string, waiting: Pick<Pending, 'text'>[]): string {
  let text = draft
  for (const p of waiting) {
    if (holds(text, p.text)) continue
    text = text.trim() ? `${text.trimEnd()}\n\n${p.text}` : p.text
  }
  return text
}

/** Your message box with a refused message back in it: what you began to write since, or another refused one, stays. */
export const backInto = (draft: string, text: string) => unsentInto(draft, [{ text }])

/** What the dimmed copy says under it. Claude takes a message sent while it works only between two steps. */
export const pendingNote = (p: Pending, busy: boolean, now: number, who = 'Claude', over = false) =>
  over ? t('terminals.chat.pending.notSent', { who })  // its session ended before it took this one
  : busy && now - p.at >= QUEUED_MS ? t('terminals.chat.pending.waiting', { who }) : t('terminals.chat.pending.sending')
