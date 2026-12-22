import { useEffect, useState } from 'react'

import { t, tn } from '../../i18n'
import { call } from '../../rpc'
import type { Inside, Job } from '../../types/jobs'
import { AlertDialog } from '../ui/AlertDialog'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import { ranFor } from './format'
import { hasBegun } from './states'
import { arrayTasks, cancelId, jobPart, shortId } from './tasks'

export function CancelDialog({ cluster, job: j, appJob, onClose, onDone }: {
  cluster: string; job: Job; appJob: string; onClose: () => void; onDone: () => void
}) {
  const toast = useToast()
  const [inside, setInside] = useState<Inside | null>(null)
  useEffect(() => {
    call<Inside>('jobs.inside', { cluster, job_id: j.job_id })
      .then(setInside)
      .catch(() => setInside({ sessions: [], app_node: false }))
  }, [cluster, j.job_id])

  const running = hasBegun(j.state)
  const tasks = arrayTasks(j.job_id)
  const part = jobPart(j)
  const target = cancelId(j)
  const id = shortId(target)
  const appNode = inside?.app_node || appJob === j.job_id

  const confirm = () => {
    onClose()
    toast(appNode && running ? t('clusters.jobs.cancel.releasing', { node: j.where })
      : t('clusters.jobs.cancel.cancelling', { id }))
    call<{ gone: boolean }>('jobs.cancel', { cluster, job_id: target })
      .then(({ gone }) => toast(t(gone ? 'clusters.jobs.cancel.cancelled' : 'clusters.jobs.cancel.stillStopping',
        { id })))
      .catch((e: Error) => toast(t('clusters.jobs.cancel.couldNotCancel', { id, error: e.message })))
      .finally(onDone)
  }
  const stopToo = inside && inside.sessions.length > 0 &&
    <p>{t('clusters.jobs.cancel.theseStopToo', { names: inside.sessions.join(', ') })}</p>

  if (appNode && running) return (
    <AlertDialog title={t('clusters.jobs.cancel.releaseTitle', { node: j.where })}
      keep={t('clusters.jobs.cancel.keepIt')} act={t('clusters.jobs.cancel.releaseNode')} onAct={confirm}
      onClose={onClose}>
      <p>{t('clusters.jobs.cancel.anythingStops')}</p>
      {stopToo}
    </AlertDialog>
  )
  return (
    <AlertDialog
      title={j.name ? t('clusters.jobs.cancel.titleNamed', { name: j.name })
        : t('clusters.jobs.cancel.titleJob', { id })}
      keep={t(running ? 'clusters.jobs.cancel.keepRunning' : 'clusters.jobs.cancel.keepWaiting')}
      act={tasks ? tn('clusters.jobs.cancel.cancelTasks', tasks.count)
        : t(!part ? 'clusters.jobs.cancel.cancelJob' : part.whole ? 'clusters.jobs.cancel.cancelAllParts'
          : 'clusters.jobs.cancel.cancelPart')}
      disabled={!inside} onAct={confirm} onClose={onClose}>
      <p>{running ? t('clusters.jobs.cancel.hasRun', { time: ranFor(j.elapsed) })
        : t(j.state === 'CONFIGURING' ? 'clusters.jobs.cancel.nodeStarting' : 'clusters.jobs.cancel.stillWaiting')}</p>
      {tasks && <p className="max-h-40 overflow-y-auto">
        {tn('clusters.jobs.cancel.tasks', tasks.count, { list: tasks.list })}</p>}
      {part && <p>{part.whole ? t('clusters.jobs.cancel.allParts', { job: part.job })
        : t('clusters.jobs.cancel.onePart', { job: part.job, id })}</p>}
      {stopToo}
      {appNode && <p>{t('clusters.jobs.cancel.terminalsStop')}</p>}
      {!inside && <p className="flex items-center gap-2 text-sm"><Spinner size={14} />
        {t('clusters.jobs.cancel.checking')}</p>}
    </AlertDialog>
  )
}
