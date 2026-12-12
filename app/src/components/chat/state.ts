// What the Chat view knows about one tab, and how each read adds to it.
import { t } from '../../i18n'
import type { ChatEvent, ReadAnswer, Screen } from './model'

export type State = { events: ChatEvent[]; file: string; offset: number; trimmed: boolean; waiting: boolean
  unknown: boolean; cwd: string; screen: Screen | null; error: string; since: number
  links: Record<string, string>  // each line of this file -> the line it hangs from (see items in model.ts)
  using: { model: string; effort: string } }  // what Claude's latest answer used ('' unknown)

export const empty = (): State => ({ events: [], file: '', offset: -1, trimmed: false, waiting: true, unknown: false,
  cwd: '', screen: null, error: '', since: 0, links: {}, using: { model: '', effort: '' } })

/** Merge one read into the state: new events after the old, a new file after a note. */
export function merge(s: State, r: ReadAnswer): State {
  if (r.waiting) return { ...s, waiting: !s.file, unknown: !!r.unknown, error: '', cwd: s.cwd || r.cwd || '' }
  const switched = !!s.file && !!r.file && r.file !== s.file
  const events = r.reset ? [] : s.events
  const links = r.reset || switched ? {} : { ...s.links }  // a new file links only its own lines
  for (const [line, before] of r.links ?? []) links[line] = before
  const note: ChatEvent[] = switched ? [{ kind: 'note', id: `new-${r.file}`, text: t('terminals.chat.newConversation') }] : []
  const seen = new Set(events.map((e) => e.id))
  const fresh = (r.events ?? []).filter((e) => !seen.has(e.id))
  const using = { model: r.now?.model || s.using.model, effort: r.now?.effort || s.using.effort }
  return { ...s, using, waiting: false, unknown: false, error: '', file: r.file ?? s.file, offset: r.offset ?? s.offset,
    trimmed: s.file ? s.trimmed : !!r.trimmed, cwd: r.cwd || s.cwd, events: [...events, ...note, ...fresh], links }
}
