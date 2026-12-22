// What you type in a Claude tab's chat box, kept until you send it. It lived only in the chat view, so it went when
// the view did: another page, the Terminal view, a reload (a quick fix), a command from the / menu
// (2026-11-23 report: "she wrote long text ... all the text disappeared"). Kept on this computer only.
import { clearHeld, moveHeld } from './held'

const PREFIX = 'hpchub-chat-draft:'
export const DRAFT_MAX = 200_000  // characters kept at most

const keyOf = (t: { cluster: string; session: string }) => `${PREFIX}${t.cluster}/${t.session}`

export function loadDraft(t: { cluster: string; session: string }): string {
  try { return localStorage.getItem(keyOf(t)) ?? '' } catch { return '' }  // quiet: no storage
}

/** Keep text for the tab; empty (sent, or cleared) forgets it. */
export function saveDraft(t: { cluster: string; session: string }, text: string) {
  stored(t, text)
}

/** saveDraft, saying whether the storage took it. */
function stored(t: { cluster: string; session: string }, text: string): boolean {
  try {
    if (text.trim()) localStorage.setItem(keyOf(t), text.slice(0, DRAFT_MAX))
    else localStorage.removeItem(keyOf(t))
    return true
  } catch { return false }  // quiet: storage off or full: kept while the view shows
}

/** A chat that came back (Open again, Continue) runs under a new session name: what was in the old one's box goes
 * with it, ahead of anything already typed for the new one (2026-12-06 report: a message Claude never took was
 * lost when the chat was opened again). */
export function moveDraft(cluster: string, from: string, to: string) {
  if (!from || !to || from === to) return
  moveHeld(cluster, from, to)  // and the pictures and files pasted with it
  const old = loadDraft({ cluster, session: from })
  if (!old.trim()) return
  const there = loadDraft({ cluster, session: to })
  const moved = stored({ cluster, session: to }, there.trim() ? `${old.trimEnd()}\n\n${there}` : old)
  if (moved) saveDraft({ cluster, session: from }, '')  // else it stays where it was: the only copy
}

/** Said on the window when the drafts were cleared: an open chat empties its box too. */
export const DRAFTS_CLEARED = 'hpchub-chat-drafts-cleared'

/** Settings > Clear chat previews and drafts: every chat box's unsent text on this computer goes, and nothing else
 *  kept in the window's storage. Returns how many went. */
export function clearDrafts(store: Pick<Storage, 'length' | 'key' | 'removeItem'> = localStorage): number {
  const keys: string[] = []
  for (let i = 0; i < store.length; i++) {
    const k = store.key(i)
    if (k?.startsWith(PREFIX)) keys.push(k)
  }
  for (const k of keys) store.removeItem(k)
  clearHeld(store)  // the pictures and files waiting with them
  return keys.length
}

// What Claude's own box shows just after you send is your message on its way (the paste before Enter takes it, or
// Claude's "[Pasted text #1 +12 lines]" for it), not text to bring back into yours. The view took it for a message
// Claude gave back and put it in the box again, so the box still showed it after it was sent (2026-11-24 report).
export const ECHO_MS = 30_000  // a send this long ago no longer explains what Claude's box shows

export type Sent = { text: string; at: number; seen: boolean }

const flat = (s: string) => s.replace(/\s+/g, ' ').trim()

/** Is what Claude's box shows (given) the message just sent? */
export function isEcho(given: string, sent: Sent | null, now = Date.now()): boolean {
  if (!sent || now - sent.at > ECHO_MS) return false
  const g = flat(given)
  if (!g) return false
  return /\[Pasted text #\d+/.test(g) || flat(sent.text).includes(g)
}
