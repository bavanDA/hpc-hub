import { Bot, Network, RefreshCw } from 'lucide-react'
import { useState } from 'react'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import { AGENT_NAMES, type TmuxSession } from '../../types/terminals'
import { shortName } from '../clusters/loginCopy'
import { useClusters } from '../clusters/store'
import { EButton } from '../e/EButton'
import { EmptyState } from '../e/EmptyState'
import { EPage } from '../e/EPage'
import { IconBtn } from '../e/IconBtn'
import { ItemRow } from '../e/ItemRow'
import { List } from '../e/List'
import { hasSeveralClusters } from '../multirun/picks'
import { useSeveral } from '../multirun/switch'
import { RunPickDialog } from '../multirun/RunPickDialog'
import { useListings, useLive } from '../terminals/data'
import { SessionMenu } from '../terminals/SessionMenu'
import { openSession } from '../terminals/tabs'
import { useTools } from '../tools/useTools'
import { Spinner } from '../ui/Spinner'
import { iconOf } from './startable'
import { StartMenu } from './StartMenu'

/** "Claude · thesis" -> "thesis": the agent's name is on the line below. */
function title(s: TmuxSession): string {
  const full = s.title || s.name
  const agent = `${AGENT_NAMES[s.agent]} · `
  return full.startsWith(agent) ? full.slice(agent.length) : full
}

export function Running() {
  const { clusters } = useClusters()
  const live = useLive()
  const { listings, refresh } = useListings(live)
  const tools = useTools()
  const go = useGo()
  const [several, setSeveral] = useState(false)
  const canTurbo = useSeveral() && hasSeveralClusters(clusters)
  const rows: { cluster: string; name: string; s: TmuxSession }[] = []
  for (const c of live) {
    for (const s of listings[c.id]?.listing?.sessions ?? []) {
      if (s.agent && s.agent !== 'term' && AGENT_NAMES[s.agent]) rows.push({ cluster: c.id, name: shortName(c), s })
    }
  }
  const loading = live.some((c) => !listings[c.id])

  return (
    <EPage note={live.length ? '' : t('terminals.agents.running.connect')} actions={<>
      {loading && <Spinner />}
      <IconBtn icon={RefreshCw} label={t('common.refresh')} onClick={refresh} />
      {canTurbo && <EButton icon={Network} onClick={() => setSeveral(true)}>{t('multirun.start.menu')}</EButton>}
      <StartMenu onStart={(cluster, name, key) => tools.open(cluster, name, key)} />
    </>}>
      {!rows.length && !loading && <EmptyState icon={Bot} title={t('terminals.agents.running.none')}
        text={t('terminals.agents.running.noneNote')} />}
      {!!rows.length && (
        <List>
          {rows.map(({ cluster, name, s }) => (
            <ItemRow key={`${cluster}/${s.name}`} icon={iconOf(s.agent)} label={title(s)}
              onPress={() => { openSession(cluster, s); go('terminals') }}
              sub={[AGENT_NAMES[s.agent], name, s.node, s.attached ? t('terminals.session.openElsewhere') : ''].filter(Boolean)
                .join(' · ')}
              trailing={<SessionMenu target={{ cluster, name: s.name, kind: s.kind, node: s.node, title: s.title }}
                onChanged={refresh} />} />
          ))}
        </List>
      )}
      {tools.dialog}
      {several && <RunPickDialog onClose={() => setSeveral(false)} />}
    </EPage>
  )
}
