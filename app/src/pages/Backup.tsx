import { CircleAlert } from 'lucide-react'

import { BackupFlow } from '../components/backup/BackupFlow'
import { shortName } from '../components/backup/format'
import { useActiveCluster } from '../components/clusters/active'
import { NoSlurm } from '../components/clusters/NoSlurm'
import { NotConnected } from '../components/clusters/NotConnected'
import { noSlurm } from '../components/clusters/server'
import { EmptyState } from '../components/e/EmptyState'
import { Spinner } from '../components/ui/Spinner'
import { t } from '../i18n'

export function Backup() {
  const { clusters, cluster, session, connected, error } = useActiveCluster()
  if (error) return <EmptyState icon={CircleAlert} title={t('app.backupPage.couldNotLoad')} text={error} report />
  if (!clusters || !cluster) return <div className="grid h-full place-items-center"><Spinner size={24} /></div>
  if (noSlurm(cluster, session)) return <NoSlurm cluster={cluster} />
  if (!connected) return <NotConnected cluster={cluster} session={session} what={t('app.backupPage.what')} />
  return <BackupFlow key={cluster.id} id={cluster.id} name={shortName(cluster.name)} />
}
