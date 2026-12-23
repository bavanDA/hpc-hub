// What becomes of your waiting messages (held.ts) once their agent has ended, its chat shown or not. The agent may have
// taken one just before, so its file is read on to the end first. After ten seconds the view says that it can't tell, for
// sending an agent the same message twice can do harm. It says "not sent" only of Claude's, whose queue goes with it,
// and only once the file it was sent in was read whole after SURE, with no other chat written in its folder since it was
// sent: the tab may have been in that one (/clear, /resume in the terminal). Another agent may still take it (ChatGPT's
// server goes on in the background).
// Every window that shows the tab looks for itself, and all write to the one list. A sure answer replaces "can't tell".
import { call } from '../../rpc'
import type { Tab } from '../terminals/tabs'
import { chatAgentOf } from './agents'
import { change, held } from './held'
import { items } from './model'
import { PENDING_MS, unsentInto, without, wouldShow, type Pending } from './pending'
import { chatState, readOn } from './useChat'

const READS = [0, 3_000, 7_000]  // before each read: a file written on another node shows up here seconds later
const LATER = 30_000  // and then, for a message that may still be taken
const SURE = 65_000  // an NFS client may show a file as it was up to 60 s ago (its default, acregmax)
const CLOCKS = 10_000  // a file written this much before the message still counts as written since
const AT_ONCE = 3  // tabs read at the same time: a node that goes ends all of its chats together
const checks = new Map<string, object>()  // tab key -> this window's check that counts

type Where = Pick<Tab, 'key' | 'cluster' | 'session' | 'node'>
const pause = (ms: number) => new Promise((done) => setTimeout(done, ms))

let reads = 0
const queue: (() => void)[] = []
/** What the cluster answers, in turn; or, when it doesn't, without: the message says already that it can't be known. */
async function inTurn<T, N>(ask: () => Promise<T>, without: N): Promise<T | N> {
  if (reads >= AT_ONCE) await new Promise<void>((go) => queue.push(go))
  else reads++
  try {
    return await ask()
  } catch { return without  // quiet: the message says it can't be known
  } finally {
    const next = queue.shift()
    if (next) next()
    else reads--
  }
}

const shows = (key: string) => {
  const s = chatState(key)
  return { chat: s, mine: items(s.events, s.cwd, '', s.links) }
}

/** Take out the waiting messages the agent's file has by now. */
function settled(tab: Where) {
  const { chat, mine } = shows(tab.key)
  change(tab, 'pending', (ps) => without(ps, mine, '', chat))
}

/** Of those that are looked up, the ones surely not taken go back into the message box. began: when the read that got to
 * the end of file did. */
async function giveBack(tab: Where, file: string | null, began: number, goes: () => boolean) {
  const never = () => {
    const { chat, mine } = shows(tab.key)
    return file === null || file !== chat.file || chatAgentOf(tab.session)?.id !== 'claude' ? []
      : held(tab).pending.filter((p) => p.fate === 'unsure' && began - (p.since ?? began) >= SURE && wouldShow(p, mine, chat))
  }
  if (!never().length) return
  const other = await inTurn(() => call<{ ago: number | null }>('chat.elsewhere',
    { cluster: tab.cluster, session: tab.session, file }), { ago: 0 })
  const heard = Date.now()  // not when asked: the cluster looked somewhere between, and later is the safe side
  if (!goes()) return
  const back = never().filter((p) => other.ago === null || heard - other.ago * 1000 < p.at - CLOCKS)
  if (!back.length) return
  change(tab, 'text', (d) => unsentInto(d, back))
  change(tab, 'pending', (ps) => ps.map((p) => back.some((b) => b.id === p.id) ? { ...p, fate: 'notSent' } : p))
}

const cantTell = (tab: Where) => change(tab, 'pending', (ps) => ps.some((p) => p.fate === 'checking')
  ? ps.map((p) => p.fate === 'checking' ? { ...p, fate: 'unsure' } : p) : ps)

async function check(tab: Where, run: object) {
  const goes = () => checks.get(tab.key) === run
  /** Read once more; false when this check counts no longer. */
  const look = async (ms: number, sure: boolean) => {
    if (ms) await pause(ms)
    if (!goes()) return false
    const began = Date.now(), file = await inTurn(() => readOn(tab), null)
    if (!goes()) return false
    settled(tab)
    if (sure) await giveBack(tab, file, began, goes)
    return goes()
  }
  for (const ms of READS) {
    if (!await look(ms, false)) return
    if (!held(tab).pending.some((p) => p.fate === 'checking' || p.fate === 'unsure')) break
  }
  cantTell(tab)
  const goesOn = (p: Pending) => p.fate === 'unsure' && (Date.now() - p.at < PENDING_MS || Date.now() - (p.since ?? 0) < SURE + LATER)
  while (held(tab).pending.some(goesOn)) if (!await look(LATER, true)) return
  checks.delete(tab.key)
}

/** The tab's agent has ended (over), or runs, as seen at that time: it says nothing about a message sent later, or about
 * an end seen later. Called as often as you like. */
export function agentOver(tab: Where, over: boolean, seen = Infinity) {
  const { key } = tab
  if (over) {
    const ends = (p: Pending) => !p.fate && p.at < seen
    // one another window looks up, or looked up when the app was closed, is looked up here too
    if (!held(tab).pending.some((p) => ends(p) || p.fate === 'checking' && !checks.has(key))) return
    const since = Date.now()
    change(tab, 'pending', (ps) => ps.some(ends) ? ps.map((p) => ends(p) ? { ...p, fate: 'checking', since } : p) : ps)
    const run = {}
    checks.set(key, run)
    void check({ key, cluster: tab.cluster, session: tab.session, node: tab.node }, run)
    return
  }
  // it runs again, another process: what the last one had waiting is in the message box, or nobody knows
  const old = (p: Pending) => (p.fate === 'checking' || p.fate === 'notSent') && (p.since ?? 0) < seen
  if (!held(tab).pending.some(old)) return
  checks.delete(key)
  change(tab, 'pending', (ps) => ps.filter((p) => !(old(p) && p.fate === 'notSent')).map((p) => old(p) ? { ...p, fate: 'unsure' } : p))
}
