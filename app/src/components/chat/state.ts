// What the Chat view knows about one tab, and how each read adds to it.
import { t } from '../../i18n'
import type { Apart, BeforeAnswer, ChatEvent, ReadAnswer, Screen } from './model'

export type State = { events: ChatEvent[]; file: string; offset: number; trimmed: boolean; waiting: boolean
  unknown: boolean; apart: Apart | ''; cwd: string; screen: Screen | null; error: string; since: number
  start: number  // the byte the earliest event held begins at; > 0: a scroll to the top reads what came before
  older: string[]  // the events read back that way: history, shown still (arrivals.ts)
  links: Record<string, string>  // each line of this file -> the line it hangs from (see items in model.ts)
  using: { model: string; effort: string } }  // what Claude's latest answer used ('' unknown)

export const empty = (): State => ({ events: [], file: '', offset: -1, trimmed: false, waiting: true, unknown: false,
  apart: '', cwd: '', screen: null, error: '', since: 0, start: 0, older: [], links: {}, using: { model: '', effort: '' } })

/** Merge one read into the state: new events after the old, a new file after a note, or in place of them when it is
 * another chat than the one the view held (reset: /resume). A read that brought nothing new
 * gives the same state back, and one without events or links keeps the lists it had: the view works its rows out from
 * them, and did so for the whole chat every 1.5 s while nothing happened (2026-12-21 report: a long chat was slow). */
export function merge(s: State, r: ReadAnswer): State {
  if (r.waiting) return { ...s, waiting: !s.file, unknown: !!r.unknown, error: '', cwd: s.cwd || r.cwd || '' }
  const switched = !!s.file && !!r.file && r.file !== s.file
  const events = r.reset ? [] : s.events
  let links = r.reset || switched ? {} : s.links  // a new file links only its own lines
  if (r.links?.length) links = { ...links, ...Object.fromEntries(r.links) }
  const note: ChatEvent[] = switched && !r.reset ? [{ kind: 'note', id: `new-${r.file}`, text: t('terminals.chat.newConversation') }] : []
  const seen = r.events?.length ? new Set(events.map((e) => e.id)) : null
  const fresh = seen ? r.events!.filter((e) => !seen.has(e.id)) : []
  const using = { model: r.now?.model || s.using.model, effort: r.now?.effort ?? s.using.effort }  // '': a model without levels
  const begun = !s.file || switched || !!r.reset  // this read is the first of its file: its start is the file's
  const next: State = { ...s, using: using.model === s.using.model && using.effort === s.using.effort ? s.using : using,
    waiting: false, unknown: false, apart: r.apart ?? '', error: '', file: r.file ?? s.file, offset: r.offset ?? s.offset,
    trimmed: s.file && !(switched && r.reset) ? s.trimmed : !!r.trimmed, since: switched ? 0 : s.since, cwd: r.cwd || s.cwd,
    events: note.length || fresh.length ? [...events, ...note, ...fresh] : events, links,
    start: begun ? r.start ?? 0 : s.start, older: begun ? [] : s.older }
  return (Object.keys(next) as (keyof State)[]).every((k) => next[k] === s[k]) ? s : next
}

/** The screen as it was when the new look says the same, so the view has nothing to draw. A question hides
 * the mode: the last one seen stays until it is answered. Without a question none is shown when Claude names none. */
export const sameScreen = (was: Screen | null, seen: Screen): Screen => {
  const now = was && !seen.mode && seen.ask ? { ...seen, mode: was.mode } : seen
  return was && JSON.stringify(was) === JSON.stringify(now) ? was : now
}

/** What came before the earliest event held, read on a scroll to the top: in front of the rest. Nothing read and
 * no way further back (a line too long to read): start 0, so the view asks no more, and the note stays. asked: the
 * file and byte the read was for; an answer that lands once the view holds another file or start is dropped. */
export function older(s: State, r: BeforeAnswer, asked: { file: string; before: number }): State {
  if (s.file !== asked.file || s.start !== asked.before) return s
  const seen = new Set(s.events.map((e) => e.id))
  const events = r.events.filter((e) => !seen.has(e.id))
  const links = { ...s.links }
  for (const [line, before] of r.links ?? []) links[line] = before
  const start = events.length || r.start < s.start ? r.start : 0
  return { ...s, events: [...events, ...s.events], links, start, trimmed: r.trimmed,
    older: [...s.older, ...events.map((e) => e.id)] }
}
