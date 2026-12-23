// Your message in the chat the moment you send it. It showed only once Claude wrote it to its file and the next read
// brought it, seconds later, so sending looked like nothing happened (2026-11-24 report: "when I send msg in claude
// chat, it doesn't look real"). Until Claude's file has it, a dimmed copy stands at the end of the chat.
import { t } from '../../i18n'
import { isCommand, type Item } from './model'

export const QUEUED_MS = 4_000  // not in Claude's file yet after this while Claude works: it waits its turn
export const PENDING_MS = 10 * 60_000  // this long after, with nothing at work: nobody knows what became of it

/** Where it was sent, so it is looked for only in what came after: file, the agent's file shown then ('' none yet);
 * after, the last thing held of it ('' nothing); upto, how far it was read. fate: once it isn't simply on its way
 * (ending.ts): its agent ended and its file is read a last time; surely not sent; or it can't be known. since: when
 * its agent was seen to have ended. */
export type Pending = { id: string; text: string; at: number; file?: string; after?: string; upto?: number
  fate?: 'checking' | 'notSent' | 'unsure'; since?: number }

/** What a view holds of the agent's file: which one, from which byte to which, in its order. */
export type Chat = { file: string; start: number; offset: number; events: { id: string }[] }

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

type Own = Item & { kind: 'user' }
const all = (items: Item[]) => items.filter((i): i is Own => i.kind === 'user')

/** The first and the last (not itself) of your messages that can be this one, as this view holds them; null: it can't be
 * told here, for the view holds another chat, or hasn't read that far. */
function room(p: Pending, own: Own[], chat: Chat, place: Map<string, number>): [number, number] | null {
  if (p.after === undefined) return null
  const at = p.after ? place.get(p.after) : undefined
  if (at !== undefined) {
    const from = own.findIndex((i) => (place.get(i.id) ?? -1) > at)
    return [from < 0 ? own.length : from, own.length]
  }
  if (!p.file && !p.after) return chat.start ? null : [0, 1]  // it began the chat, or this is another one
  return p.file === chat.file && chat.start >= (p.upto ?? Infinity) ? [0, own.length] : null
}

/** A few characters that were in the agent's box stand in front of it (2026-12-13 report: "ثا" typed there on a Persian
 * keyboard; the dimmed copy stayed, "Sending…"). A word before a short one is a message of its own: "oh yes". */
function strayed(inFile: string, text: string): boolean {
  const want = flat(text), got = flat(inFile), more = got.length - want.length
  return more > 0 && more <= STRAY_MAX && got.endsWith(want) && (want.length > STRAY_MAX || got[more - 1] !== ' ')
}

const rows = (s: string) => s.split('\n').map(flat).filter(Boolean).join('\n')

/** Which message took each of those that waited and came in as one, each in rows of its own: when you stop Codex, it
 * takes what waits so. Two or more in the order you sent them must be all of a message that came after the last. */
function joined(waiting: Pending[], own: Own[], rooms: ([number, number] | null)[], taken: Set<number>): Map<number, number> {
  const as = new Map<number, number>()
  for (let from = 0; from < waiting.length - 1; from++) {
    for (let to = waiting.length; to > from + 1; to--) {
      const room = rooms[to - 1]
      if (!room || rooms.slice(from, to).includes(null)) continue
      const text = rows(waiting.slice(from, to).map((p) => p.text).join('\n'))
      const at = own.findIndex((i, n) => n >= room[0] && n < room[1] && !taken.has(n) && rows(i.text) === text)
      if (at < 0) continue
      taken.add(at)
      for (let n = from; n < to; n++) as.set(n, at)
      from = to - 1
      break
    }
  }
  return as
}

const heldBy = (items: Item[]): Chat => ({ file: '', start: 0, offset: 0, events: items })

function look(waiting: Pending[], items: Item[], given: string, chat: Chat) {
  const own = all(items), place = new Map(chat.events.map((e, n) => [e.id, n]))
  const rooms = waiting.map((p) => room(p, own, chat, place))
  const find = (n: number, fits: (inFile: string, text: string) => boolean) => {
    const [from, to] = rooms[n] ?? [0, 0]
    return own.findIndex((i, at) => at >= from && at < to && !taken.has(at) && fits(i.text, waiting[n].text))
  }
  const taken = new Set<number>()
  // one of several rows that came in by itself is not two others that came in as one
  waiting.forEach((p, n) => { if (rows(p.text).includes('\n')) { const at = find(n, same); if (at >= 0) taken.add(at) } })
  const lone = new Set(taken)
  const as = joined(waiting, own, rooms, taken)
  for (const at of lone) taken.delete(at)
  // those nobody knows the fate of come last: you may have sent the same again
  const order = [...waiting.keys()].sort((a, b) => Number(waiting[a].fate === 'unsure') - Number(waiting[b].fate === 'unsure') || a - b)
  for (const fits of [same, strayed]) {
    for (const n of order) {
      if (as.has(n)) continue
      const at = find(n, fits)
      if (at >= 0) { as.set(n, at); taken.add(at) }
    }
  }
  const back = (p: Pending) => !!given.trim() && flat(given) === flat(p.text)  // in the agent's box again: the note above yours says so
  const left = waiting.map((_, n) => n).filter((n) => !as.has(n) && !back(waiting[n]))
  return { own, rooms, as, left }
}

/** What is still on its way, and which messages in Claude's file took a dimmed copy's place (they come in without a
 * second rise). It goes when Claude's file got a message with its text after it was sent, one for each, when Claude gave
 * it back unsent (given: what sits in Claude's box), or when it came in as one with others (joined). */
export function settle(waiting: Pending[], items: Item[], given: string, chat = heldBy(items)): { left: Pending[]; took: string[] } {
  if (!waiting.length) return { left: waiting, took: [] }
  const { own, as, left } = look(waiting, items, given, chat)
  return { left: left.map((n) => waiting[n]), took: [...new Set(as.values())].map((at) => own[at].id) }
}

/** The list without those that went. A later one with the same text, or one that began the chat with it, is from then
 * on looked for behind the message that took the earlier one. The same list when none went. */
export function without(waiting: Pending[], items: Item[], given: string, chat = heldBy(items)): Pending[] {
  if (!waiting.length) return waiting
  const { own, rooms, as, left } = look(waiting, items, given, chat)
  if (left.length === waiting.length) return waiting
  return left.map((n) => {
    const p = waiting[n], from = rooms[n]
    if (!from) return p
    const used = [...as].filter(([m, at]) => m < n && at >= from[0] && (!p.after || flat(waiting[m].text) === flat(p.text)))
    if (!used.length) return p
    return { ...p, file: chat.file, after: own[Math.max(...used.map(([, at]) => at))].id, upto: chat.offset }
  })
}

/** Would this view hold the message, had the agent taken it: the file it was sent in, read on from there? */
export function wouldShow(p: Pending, items: Item[], chat: Chat): boolean {
  if (p.after === undefined || p.file !== chat.file) return false
  return !p.file || !!room(p, all(items), chat, new Map(chat.events.map((e, n) => [e.id, n])))
}

/** A message just sent, with this much of the agent's file held. */
export const pend = (text: string, items: Item[], _waiting: Pending[], at: number, id: string, chat = heldBy(items)): Pending =>
  ({ id, text, at, file: chat.file, after: chat.events.at(-1)?.id ?? '', upto: chat.offset })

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
  p.fate === 'notSent' ? t('terminals.chat.pending.notSent', { who })  // it ended before it took this one
  : p.fate === 'unsure' ? t('terminals.chat.pending.unsure', { who })
  : p.fate || over ? t('terminals.chat.pending.checking', { who })
  : busy && now - p.at >= QUEUED_MS ? t('terminals.chat.pending.waiting', { who }) : t('terminals.chat.pending.sending')
