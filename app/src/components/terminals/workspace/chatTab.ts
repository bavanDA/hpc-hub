// A chat started or resumed from an agent's window, Projects or Code. One you resume may have an ended tab here already
// (its job over): the chat goes on in that tab, as with its Continue button. 2026-12-09 report: it opened beside the
// ended one, and after a few times Sessions and the tabs showed the same chat three times.
import type { Command } from '../../../types/terminals'
import { moveDraft } from '../../chat/draft'
import { sameChat } from '../continueChat'
import { tabKey } from '../tabKey'
import { close, openTmux, type Tab } from '../tabs'
import { getState, getTab, select } from '../tabStore'
import { isDead, tabMark } from './marks'
import { revive } from './open'
import { getStore, keptTab } from './store'
import { noteReplaced } from './sync'

/** Show the chat's session c: in its ended tab when there is one, else as openTmux does. Answers its tab's key. */
export function openChat(cluster: string, c: Command): string {
  const key = tabKey(cluster, c.name)
  const over = (tab: Tab) => isDead(tabMark(tab, keptTab(getStore().spaces, cluster, tab.session)))
  const old = getState().tabs.filter((x) => x.cluster === cluster && x.session !== c.name
    && sameChat(x.session, c.name) && over(x))
  const own = getTab(key)  // the same job: the session has its old name, and its tab may say it ended
  const into = own ? (own.ended && own.pty === null ? own : undefined) : old.shift()
  for (const x of old) {
    moveDraft(cluster, x.session, c.name)
    close(x.key)
  }
  if (!into) return openTmux(cluster, c)
  if (into !== own) {
    noteReplaced(cluster, c.name, into.session)
    moveDraft(cluster, into.session, c.name)  // what was in its message box, not sent
  }
  revive(into, c, c.node)
  select(key)
  return key
}
