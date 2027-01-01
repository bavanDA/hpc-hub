import type { ReactNode } from 'react'

import { t } from '../../i18n'
import { shortName } from '../clusters/loginCopy'
import { noSlurm } from '../clusters/server'
import { useClusters } from '../clusters/store'
import { Menu } from '../projects/Menu'
import type { Live } from './data'
import { newTerminalWhere } from './newTerminal'

/** New terminal: opens at once with one cluster connected; with several, a small list asks which. */
export function NewTerminalMenu({ live, onNew, className, children }:
  { live: Live[]; onNew: (c?: Live) => void; className: string; children: ReactNode }) {
  const { clusters, sessions } = useClusters()
  const label = t('terminals.newTerminal.title')
  if (live.length < 2) return (
    <button type="button" aria-label={label} title={label} onClick={() => onNew(live[0])} className={className}>{children}</button>)
  const place = (c: Live) => (noSlurm(clusters?.find((x) => x.id === c.id), sessions[c.id]) ? ''
    : c.node && newTerminalWhere() === 'node' ? c.node : t('terminals.newTerminal.onLogin'))
  return (
    <Menu label={label} trigger={children} className={className}
      groups={[live.map((c) => ({ label: [shortName(c), place(c)].filter(Boolean).join(' · '), onClick: () => onNew(c) }))]} />
  )
}
