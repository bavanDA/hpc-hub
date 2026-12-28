import { CircleAlert, Server } from 'lucide-react'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import type { Cluster } from '../../types/clusters'
import { Button } from '../ui/Button'
import { EmptyState } from '../ui/EmptyState'
import { Spinner } from '../ui/Spinner'

/** A page that shows one cluster, while there is none to show: the list is on its way, or it came and is empty (you
 *  chose "Continue without clusters", and the page showed its spinner for good: 2026-12-24, the real-app test). error: the list could not be loaded, for pages that don't say so themselves. */
export function ClustersWait({ clusters, error = '', className = 'h-full' }:
  { clusters: Cluster[] | null; error?: string; className?: string }) {
  const go = useGo()
  if (!clusters && error) return <EmptyState icon={CircleAlert} title={t('clusters.jobs.page.couldNotLoadClusters')}
    text={error} report />
  if (clusters?.length !== 0) return <div className={`grid place-items-center ${className}`}><Spinner size={24} /></div>
  return <EmptyState icon={Server} title={t('clusters.none.title')} text={t('clusters.none.text')}
    action={<Button onClick={() => go('clusters')}>{t('clusters.notConnected.openClusters')}</Button>} />
}
