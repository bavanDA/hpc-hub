import { t, tn } from '../../i18n'
import { call } from '../../rpc'
import type { Job } from '../../types/jobs'
import { AlertDialog } from '../ui/AlertDialog'
import { useToast } from '../useToast'
import { nameList } from './format'
import { hasBegun } from './states'
import { arrayTasks, cancelId, jobPart, shortId } from './tasks'

const named = (j: Job) => {
  const name = j.name || t('clusters.jobs.cancelMany.jobName', { id: shortId(j.job_id) })
  const part = jobPart(j)
  if (part) return part.whole ? t('clusters.jobs.cancelMany.nameAllParts', { name })
    : t('clusters.jobs.cancelMany.nameOnePart', { name, id: j.job_id })
  const tasks = arrayTasks(j.job_id)
  return tasks ? tn('clusters.jobs.cancelMany.nameTasks', tasks.count, { name }) : name
}

/** The rows to cancel, each once: a job whose parts all stop is one of them, however many of its parts are ticked. */
function once(jobs: Job[]): { rows: Job[]; whole: string[] } {
  const whole = new Set(jobs.flatMap((j) => { const p = jobPart(j); return p?.whole ? [p.job] : [] }))
  const seen = new Set<string>()
  const rows = jobs.filter((j) => {
    const p = jobPart(j)
    if (!p || !whole.has(p.job)) return true
    if (!p.whole || seen.has(p.job)) return false
    return !!seen.add(p.job)
  })
  return { rows, whole: [...whole] }
}

/** Cancel several of your jobs at once: one question naming them, then one scancel each. */
export function CancelManyDialog({ cluster, jobs, appJob, onClose, onDone }: {
  cluster: string; jobs: Job[]; appJob: string; onClose: () => void; onDone: () => void
}) {
  const toast = useToast()
  const { rows, whole } = once(jobs)
  const n = rows.length
  const node = jobs.find((j) => j.job_id === appJob && j.state === 'RUNNING')
  const confirm = () => {
    onClose()
    toast(tn('clusters.jobs.cancelMany.cancelling', n))
    Promise.allSettled(rows.map((j) => call('jobs.cancel', { cluster, job_id: cancelId(j) })))
      .then((all) => {
        const failed = all.filter((r) => r.status === 'rejected').length
        toast(failed ? t('clusters.jobs.cancelMany.someFailed', { done: n - failed, n, failed })
          : tn('clusters.jobs.cancelMany.cancelled', n))
      })
      .finally(onDone)
  }
  return (
    <AlertDialog title={tn('clusters.jobs.cancelMany.title', n)} keep={t('clusters.jobs.cancelMany.keepThem')}
      act={tn('clusters.jobs.cancelMany.act', n)} onAct={confirm} onClose={onClose}>
      <p>{nameList(rows.map(named))}</p>
      {whole.length > 0 && <p>{tn('clusters.jobs.cancelMany.allParts', whole.length, { list: whole.join(', ') })}</p>}
      <p>{t(!jobs.some((j) => hasBegun(j.state)) ? 'clusters.jobs.cancelMany.allWaiting'
        : jobs.every((j) => hasBegun(j.state)) ? 'clusters.jobs.cancelMany.allRunning'
          : 'clusters.jobs.cancelMany.some')}</p>
      {node && <p>{t('clusters.jobs.cancelMany.appNode', { node: node.where })}</p>}
    </AlertDialog>
  )
}
