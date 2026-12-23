// What becomes of your waiting messages (held.ts) once their agent has ended, its chat shown or not. The agent may have
// taken one just before, so its file is read on to the end first. One that isn't there was never sent when the agent is
// Claude, whose queue goes with it, and that file is the one it was sent in: the tab may have gone on in another chat
// (/clear, /resume in the terminal). Another agent may still take it (ChatGPT's server goes on in the background), and a
// file that can't be read says nothing: then nobody knows, and the view says that, for sending an agent the same message
// twice can do harm.
// Every window that shows the tab looks for itself, and all write to the one list. A sure answer replaces "can't tell".
import type { Tab } from '../terminals/tabs'
import { chatAgentOf } from './agents'
import { change, held } from './held'
import { items } from './model'
import { PENDING_MS, unsentInto, without, wouldShow, type Pending } from './pending'
import { chatState, readOn } from './useChat'

const READS = [0, 3_000, 7_000]  // before each read: a file written on another node shows up here seconds later
const LATER = 30_000  // and then, for a message that may still be taken
const AT_ONCE = 3  // tabs read at the same time: a node that goes ends all of its chats together
const checks = new Map<string, object>()  // tab key -> this window's check that counts

type Where = Pick<Tab, 'key' | 'cluster' | 'session' | 'node'>
const pause = (ms: number) => new Promise((done) => setTimeout(done, ms))

let reads = 0
const queue: (() => void)[] = []
/** The file read to its end; null when it can't be read. */
async function readToEnd(tab: Where): Promise<string | null> {
  if (reads >= AT_ONCE) await new Promise<void>((go) => queue.push(go))
  else reads++
  try {
    return await readOn(tab)
  } catch { return null  // quiet: the message says it can't be known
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

/** Those surely not taken go back into the message box; of the others nobody knows. */
function decide(tab: Where, file: string | null) {
  const { chat, mine } = shows(tab.key)
  const queued = file !== null && file === chat.file && chatAgentOf(tab.session)?.id === 'claude'
  const back = (p: Pending) => (p.fate === 'checking' || p.fate === 'unsure') && queued && wouldShow(p, mine, chat)
  const never = held(tab).pending.filter(back)
  if (never.length) change(tab, 'text', (d) => unsentInto(d, never))
  change(tab, 'pending', (ps) => ps.some((p) => p.fate === 'checking' || back(p))
    ? ps.map((p) => back(p) ? { ...p, fate: 'notSent' } : p.fate === 'checking' ? { ...p, fate: 'unsure' } : p) : ps)
}

async function check(tab: Where, run: object) {
  const goes = () => checks.get(tab.key) === run
  let file: string | null = null
  for (const ms of READS) {
    if (ms) await pause(ms)
    if (!goes()) return
    file = await readToEnd(tab)
    if (!goes()) return
    settled(tab)
    if (!held(tab).pending.some((p) => p.fate === 'checking' || p.fate === 'unsure')) break
  }
  decide(tab, file)
  while (held(tab).pending.some((p) => p.fate === 'unsure' && Date.now() - p.at < PENDING_MS)) {
    await pause(LATER)
    if (!goes()) return
    await readToEnd(tab)
    if (!goes()) return
    settled(tab)
  }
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
