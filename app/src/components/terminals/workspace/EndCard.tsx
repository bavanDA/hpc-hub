import { RotateCw, Server } from 'lucide-react'

import { t } from '../../../i18n'
import { tabWindow } from '../../app/windowNumber'
import { useClusters } from '../../clusters/store'
import { Button } from '../../ui/Button'
import { Spinner } from '../../ui/Spinner'
import { close, type Tab } from '../tabs'
import { askMain } from '../window/ask'
import { continueTab } from './continue'
import { canBringBack, chatOf } from './picks'
import { StateMark } from './StateMark'
import type { TabFacts } from './useMark'
import { clock, goneText } from './words'

/** What a tab whose session isn't running says, under its chat or its last screen: why it stopped, and Continue
 *  (on the node you have, or through the Get a node window set to the ended job's size). Nothing for other tabs. */
export function EndCard({ tab, facts }: { tab: Tab; facts: TabFacts }) {
  const { clusters } = useClusters()
  const { mark, kept, job, node } = facts
  const chat = !!chatOf(tab.session)
  const cluster = clusters?.find((c) => c.id === tab.cluster)
  const can = canBringBack(tab.session)

  if (mark === 'waiting' || mark === 'starting') {
    return (
      <Card>
        <h4 className="flex items-center gap-2 font-semibold"><Spinner />
          {mark === 'waiting' ? t('terminals.bringBack.card.waiting')
            : !node ? t('terminals.bringBack.card.startingHere')
            : t('terminals.bringBack.card.starting', { node })}</h4>
        <p className="text-sm text-dim">
          {chat ? t('terminals.bringBack.card.chatComes') : t('terminals.bringBack.card.terminalComes')}</p>
      </Card>
    )
  }
  if (!kept || (mark !== 'gone' && mark !== 'ended')) return null

  // on the node you have now, or a window for a new one, set to the size of the job that ended
  const bring = (again: boolean, fresh = false) => continueTab(tab.cluster, cluster, kept, job, node, again, fresh)
  const closeTab = <Button kind="ghost" onClick={() => tabWindow ? void askMain({ what: 'close' }) : close(tab.key)}>{t('terminals.bringBack.card.closeTab')}</Button>

  if (mark === 'ended') {
    return (
      <Card>
        <h4><StateMark mark="ended" /></h4>
        <p className="text-sm text-dim">{t(chat ? 'terminals.bringBack.card.endedChat' : 'terminals.bringBack.card.ended',
          { time: clock(kept.ended) })}</p>
        <div className="mt-1 flex flex-wrap gap-2">
          {can && <Button kind="primary" onClick={() => bring(true)}><RotateCw size={15} />
            {t('terminals.bringBack.card.openAgain')}</Button>}
          {closeTab}
        </div>
      </Card>
    )
  }
  const what = !can ? t('terminals.bringBack.card.cannot')
    : chat ? t('terminals.bringBack.card.chatWhat')
    : t('terminals.bringBack.card.shellWhat', { folder: kept.folder || '~' })
  return (
    <Card>
      <h4><StateMark mark="gone" /></h4>
      <p className="text-sm text-dim">{goneText(kept, job)} {what}</p>
      <div className="mt-1 flex flex-wrap gap-2">
        {can && <Button kind="primary" onClick={() => bring(false)}><RotateCw size={15} />
          {node ? t('terminals.bringBack.card.continueOn', { node }) : t('common.continue')}</Button>}
        {can && node && cluster && <Button kind="secondary" onClick={() => bring(false, true)}><Server size={15} />
          {t('terminals.bringBack.card.requestNewNode')}</Button>}
        {closeTab}
      </div>
    </Card>
  )
}

function Card({ children }: { children: React.ReactNode }) {
  return (
    <div role="status" className="flex w-[560px] max-w-full flex-col gap-2 rounded-xl border border-line-strong
      bg-window px-4 py-3.5 shadow-[var(--shadow-menu)]">{children}</div>
  )
}

/** The card over the bottom of a tab's chat or terminal (pointer-events only on the card itself). */
export function EndDock({ tab, facts }: { tab: Tab; facts: TabFacts }) {
  return (
    <div className="pointer-events-none absolute inset-x-4 bottom-3.5 z-10 flex justify-center *:pointer-events-auto">
      <EndCard tab={tab} facts={facts} />
    </div>
  )
}
