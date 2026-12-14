import { ServerOff, SquareTerminal } from 'lucide-react'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import type { Cluster } from '../../types/clusters'
import { Button } from '../ui/Button'
import { EmptyState } from '../ui/EmptyState'

/** A page that needs Slurm (Jobs, Usage, Backup, Schedules), on a server you added that has none. */
export function NoSlurm({ cluster }: { cluster: Pick<Cluster, 'id' | 'name'> }) {
  const go = useGo()
  return <EmptyState icon={ServerOff} title={t('clusters.server.noSlurmTitle', { name: cluster.name })}
    text={t('clusters.server.noSlurmText', { name: cluster.name })}
    action={<Button onClick={() => go('terminals', { cluster: cluster.id, new: '1' })}>
      <SquareTerminal size={16} />{t('clusters.card.terminal')}</Button>} />
}
