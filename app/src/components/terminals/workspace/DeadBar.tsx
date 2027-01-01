import { ListChecks, Loader2, Server } from 'lucide-react'

import { t } from '../../../i18n'
import { useEnabled } from '../monitorBarSetting'
import type { TabFacts } from './useMark'
import { barText, clock } from './words'

/** The bar under a terminal whose session isn't running: red when its node is gone, grey when it ended by itself,
 *  a spinner while it comes back. Live sessions keep the usual bar (MonitorBar). */
export function DeadBar({ facts }: { facts: TabFacts }) {
  const on = useEnabled()
  const { mark, kept, job, node } = facts
  if (!on || (!kept && mark !== 'waiting' && mark !== 'starting')) return null
  const base = 'flex h-6 shrink-0 items-center gap-4 overflow-hidden border-t border-line px-2.5 font-mono text-xs '
    + 'whitespace-nowrap'
  const item = (Icon: typeof Server, text: string) => (
    <span className="flex shrink-0 items-center gap-1"><Icon size={13} strokeWidth={2.25} className="shrink-0" />{text}</span>
  )
  if (mark === 'gone' && kept) {
    const where = kept.node || job.node || ''
    return (
      <div role="status" className={`${base} bg-bad-bg font-semibold text-bad`}>
        {item(Server, t('terminals.bringBack.bar.nodeGone', { node: where }))}
        {item(ListChecks, barText(kept, job))}
      </div>
    )
  }
  if (mark === 'ended' && kept) {
    return (
      <div className={`${base} bg-view text-dim`}>
        {item(Server, kept.node || t('terminals.monitor.loginNode'))}
        {item(ListChecks, t('terminals.bringBack.bar.ended', { time: clock(kept.ended) }))}
      </div>
    )
  }
  return (
    <div className={`${base} bg-view text-dim`}>
      <span className="flex items-center gap-1.5"><Loader2 size={12} className="animate-spin" />
        {mark === 'waiting' ? t('terminals.bringBack.bar.waiting')
          : !node ? t('terminals.bringBack.bar.startingHere') : t('terminals.bringBack.bar.starting', { node })}</span>
    </div>
  )
}
