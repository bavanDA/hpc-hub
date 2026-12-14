import { useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { stateLabel, type Cluster, type Session } from '../../types/clusters'
import { setActiveCluster } from '../clusters/active'
import { shortName } from '../clusters/loginCopy'
import { noSlurm } from '../clusters/server'
import { SessionDot } from '../clusters/SessionDot'
import { ConfirmDialog } from '../e/ConfirmDialog'
import { ContextMenu, type MenuItem } from '../files/ContextMenu'
import { sayStopFailed } from '../stopFailed'
import { useToast } from '../useToast'
import type { Page } from './pages'
import { leftText, useTimeLeft } from './watch'

export function FooterLine({ c, s, onPick }: { c: Cluster; s: Session; onPick: (p: Page) => void }) {
  const left = useTimeLeft(c.id, s.job ?? '')
  const toast = useToast()
  const [menuAt, setMenuAt] = useState<{ x: number; y: number } | null>(null)
  const [ask, setAsk] = useState<'' | 'release' | 'disconnect'>('')
  const what = !s.connected ? (s.state === 'Connected' ? t('app.footer.vpnOnly') : stateLabel(s.state))
    : s.node ? [s.node, left !== null && leftText(left)].filter(Boolean).join(' · ')
      : noSlurm(c, s) ? stateLabel(s.state) : t('app.footer.noNode')  // a server without Slurm never has a node
  // Release node whose cancel failed: said with Try again, and the node stays
  const run = (method: string) => {
    call(method, { cluster: c.id }).catch((e) => sayStopFailed(toast, e, () => run(method)))
  }
  // right click: Release node and Disconnect, red, as in the card's ⋮ menu (2026-12-01, the owner)
  const items: MenuItem[] = [
    ...(s.connected && s.node ? [{ label: s.owned ? t('app.footer.release') : t('app.footer.stopUsing'), danger: true,
      onClick: () => (s.owned ? setAsk('release') : run('clusters.release_node')) }] : []),
    ...(s.state === 'Connected' ? [{ label: t('app.footer.disconnect'), danger: true,
      onClick: () => (s.node && s.owned ? setAsk('disconnect') : run('clusters.disconnect')) }] : []),
  ]
  const short = shortName(c)
  return (
    <>
      <button onClick={() => { setActiveCluster(c.id); onPick('clusters') }} title={t('app.footer.tip', { name: c.name, what })}
        onContextMenu={(e) => {
          if (!items.length) return
          e.preventDefault()
          setMenuAt({ x: e.clientX, y: e.clientY })
        }}
        className="flex w-full items-center gap-2.5 rounded-md px-3 py-1.5 text-left hover:bg-hover">
        <SessionDot session={s} />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-semibold">{short}</span>
          <span className={`block truncate text-xs ${left !== null && left <= 15 * 60 ? 'font-semibold text-text' : 'text-dim'}`}>
            {what}</span>
        </span>
      </button>
      {menuAt && <ContextMenu x={menuAt.x} y={menuAt.y} sections={[items]} onClose={() => setMenuAt(null)} />}
      {ask === 'release' && <ConfirmDialog title={t('app.footer.releaseAsk', { node: s.node ?? '' })} danger
        keep={t('app.footer.keepIt')} confirm={t('app.footer.release')} onConfirm={() => run('clusters.release_node')} onClose={() => setAsk('')}
        text={<><p>{t('app.footer.releaseStops')}</p><p>{t('app.footer.releaseStay')}</p></>} />}
      {ask === 'disconnect' && <ConfirmDialog title={t('app.footer.disconnectAsk', { name: short })} keep={t('app.footer.stay')}
        confirm={t('app.footer.disconnect')} text={t('app.footer.disconnectText', { node: s.node ?? '' })}
        onConfirm={() => run('clusters.disconnect')} onClose={() => setAsk('')} />}
    </>
  )
}
