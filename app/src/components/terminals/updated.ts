// After an agent is updated: its chats that were already running keep the old version until they restart, so each one
// says so in its tab, with a button that restarts it in the same chat.
import { t } from '../../i18n'
import { call } from '../../rpc'
import type { Listing } from '../../types/terminals'
import { onRestarted, restartAgent } from '../chat/restart'
import { banner, dismiss, replaceBanner } from './banners'
import { tabKey } from './tabKey'
import type { Tab } from './tabs'
import { getState, getTab, subscribe } from './tabStore'

type Old = { cluster: string; session: string; node: string; title: string; who: string; version: string; bar: string }
const old = new Map<string, Old>()  // tab key -> a chat still on the old version

const drop = (key: string) => {
  const o = old.get(key), tab = getTab(key)
  old.delete(key)
  if (o?.bar && tab) dismiss(tab, o.bar)
}

// restarted from its own menu too: nothing of it is old any more
onRestarted.add((key) => { if (old.has(key)) drop(key) })

/** Restarts one chat; while it replies its tab asks first, as Restart in Chat does. */
async function restart(key: string, force = false): Promise<boolean> {
  const o = old.get(key)
  if (!o) return true
  const tab = getTab(key)
  try {
    const got = await restartAgent({ key, cluster: o.cluster, session: o.session, node: o.node, title: o.title }, force)
    if (got !== 'ask') { drop(key); return true }
    if (tab) o.bar = replaceBanner(tab, o.bar, t('terminals.updated.busy', { who: o.who }), t('terminals.updated.anyway'), () => void restart(key, true))
  } catch (e) {
    if (tab) o.bar = replaceBanner(tab, o.bar, t('terminals.updated.failed', { who: o.who, error: (e as Error).message }), t('terminals.updated.restart'), () => void restart(key))
  }
  return false
}

const say = (tab: Tab, o: Old) => banner(tab, t('terminals.updated.bar', { who: o.who, version: o.version }),
  t('terminals.updated.restart'), () => void restart(tab.key))

// a chat opened as a tab only later says it then
subscribe(() => {
  for (const tab of getState().tabs) {
    const o = old.get(tab.key)
    if (!o || o.bar) continue
    o.bar = 'soon'  // banner() tells the subscribers again
    o.bar = say(tab, o)
  }
})

/** The agent was just updated: marks its running chats. Answers their keys. */
export async function markOld(cluster: string, agent: string, who: string, version: string): Promise<string[]> {
  const { sessions } = await call<Listing>('terminals.list', { cluster })
  const mine = sessions.filter((s) => s.name.startsWith(`hpchub-${agent}-`))
  for (const s of mine) {
    const key = tabKey(cluster, s.name)
    drop(key)
    const o: Old = { cluster, session: s.name, node: s.node, title: s.title, who, version, bar: '' }
    old.set(key, o)
    const tab = getTab(key)
    if (tab) { o.bar = 'soon'; o.bar = say(tab, o) }
  }
  return mine.map((s) => tabKey(cluster, s.name))
}

/** Restarts them all; the ones replying now are left, and ask in their own tab. Answers how many restarted. */
export async function restartOld(keys: string[]): Promise<number> {
  const got = await Promise.all(keys.map((k) => restart(k)))
  return got.filter(Boolean).length
}
