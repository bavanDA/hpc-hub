import { Server } from 'lucide-react'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import type { Cluster } from '../../types/clusters'
import { Button } from '../ui/Button'
import { EmptyState } from '../ui/EmptyState'
import { Spinner } from '../ui/Spinner'

/** A page that shows one cluster, while there is none to show: the list is on its way, or it came and is empty (you
 *  chose "Continue without clusters", and the page showed its spinner for good: 2026-12-24, the real-app test). */
export function ClustersWait({ clusters, className = 'h-full' }: { clusters: Cluster[] | null; className?: string }) {
  const go = useGo()
  if (clusters?.length !== 0) return <div className={`grid place-items-center ${className}`}><Spinner size={24} /></div>
  return <EmptyState icon={Server} title={t('clusters.none.title')} text={t('clusters.none.text')}
    action={<Button onClick={() => go('clusters')}>{t('clusters.notConnected.openClusters')}</Button>} />
}
