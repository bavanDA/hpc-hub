// Restart's two decisions, apart from its button (RestartButton.tsx): whether a tab offers it, and what one press did.
import { call } from '../../rpc'
import type { Tab } from '../terminals/tabs'
import { pressed } from './useChat'

export type Restarted = { restarted: boolean; busy?: boolean; resumed?: boolean }
export type Where = Pick<Tab, 'key' | 'cluster' | 'session' | 'node' | 'title'>

/** Offered on a tab of the app's own agent while its session runs; over: it doesn't (ended, its node gone, coming
 *  back), and the tab's card offers Continue. */
export const offersRestart = (tab: Pick<Tab, 'cluster' | 'session' | 'ended'>, over: boolean) =>
  !over && !tab.ended && !!tab.cluster && !!tab.session

/** Told of each chat that restarted, whichever button did it (terminals/updated.ts). */
export const onRestarted = new Set<(key: string) => void>()

/** One press: ask: the agent is replying, so nothing was done and you are asked first; done: it goes on with the
 *  same chat; fresh: it had saved no chat yet, so it started as it first did. force: you said the reply may stop. */
export async function restartAgent(tab: Where, force: boolean): Promise<'ask' | 'done' | 'fresh' | 'none'> {
  const r = await pressed(tab.key, () => call<Restarted>('tools.agent_restart', { cluster: tab.cluster,
    session: tab.session, node: tab.node, title: tab.title, force }))
  if (r.restarted) onRestarted.forEach((fn) => fn(tab.key))
  return r.busy ? 'ask' : !r.restarted ? 'none' : r.resumed ? 'done' : 'fresh'
}
