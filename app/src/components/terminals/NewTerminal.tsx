import { useState } from 'react'

import { t } from '../../i18n'
import { shortName } from '../clusters/loginCopy'
import { noSlurm } from '../clusters/server'
import { useClusters } from '../clusters/store'
import { EDialog } from '../e/EDialog'
import { Field } from '../e/Field'
import { MainButton } from '../e/MainButton'
import { Segments } from '../e/Segments'
import { useToast } from '../useToast'
import type { Live } from './data'
import { NewTerminalPick } from './NewTerminalPick'
import { openNew } from './tabs'

export function NewTerminalDialog({ live, cluster: start = '', folder: startIn = '', onClose, onOpened }:
  { live: Live[]; cluster?: string; folder?: string; onClose: () => void; onOpened: () => void }) {
  const toast = useToast()
  const [name, setName] = useState(() => t('terminals.newTerminal.defaultName', { time: new Date().toTimeString().slice(0, 5) }))
  const [picked, setCluster] = useState(start)
  const c = live.find((x) => x.id === picked) ?? live[0]
  const cluster = c?.id ?? ''
  const [node, setOnNode] = useState<boolean | null>(null)  // null: the compute node when there is one
  const onNode = node ?? Boolean(c?.node)
  const [folder, setFolder] = useState(startIn || '~')
  // a server you added without Slurm has no login node and no compute node: the terminal opens on the server
  const { clusters, sessions } = useClusters()
  const bare = noSlurm(clusters?.find((x) => x.id === cluster), sessions[cluster])

  const create = () => {
    onClose()
    openNew(cluster, { name: name.trim() || t('terminals.newTerminal.name'), node: onNode && Boolean(c?.node), folder: folder.trim() || '~',
      color: '' }).then(onOpened).catch((e: Error) => toast(t('terminals.newTerminal.couldNotOpen', { error: e.message })))
  }
  const where = onNode && c?.node ? 'node' : 'login'
  const places = c?.node ? [['login', t('terminals.newTerminal.loginNode')], ['node', t('terminals.newTerminal.node', { node: c.node })]] as const
    : [['login', t('terminals.newTerminal.loginNode')]] as const

  return (
    <EDialog title={t('terminals.newTerminal.title')} onClose={onClose}
      actions={<MainButton disabled={!cluster} onClick={create}>{t('terminals.newTerminal.open')}</MainButton>}>
      <div className="flex flex-col gap-1 px-5">
        <Field label={t('terminals.newTerminal.nameLabel')} autoFocus value={name} onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && create()} />
        {live.length > 1 && <NewTerminalPick label={t('terminals.newTerminal.cluster')}>
          <Segments label={t('terminals.newTerminal.cluster')} value={cluster} options={live.map((x) => [x.id, shortName(x)] as const)}
            onChange={(id) => { setCluster(id); setOnNode(null) }} />
        </NewTerminalPick>}
        {!bare && <NewTerminalPick label={t('terminals.newTerminal.runOn')} hint={where === 'node' ? t('terminals.newTerminal.hintNode')
          : c?.node ? t('terminals.newTerminal.hintLogin') : t('terminals.newTerminal.hintNoNode')}>
          <Segments label={t('terminals.newTerminal.runOn')} value={where} options={places} onChange={(v) => setOnNode(v === 'node')} />
        </NewTerminalPick>}
        <Field label={t('terminals.newTerminal.startIn')} value={folder} onChange={(e) => setFolder(e.target.value)}
          placeholder={t('terminals.newTerminal.startInPlaceholder')} />
      </div>
    </EDialog>
  )
}
