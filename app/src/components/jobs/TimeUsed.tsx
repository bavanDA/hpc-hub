import { t } from '../../i18n'
import type { Job } from '../../types/jobs'
import { Meter } from '../ui/Meter'
import { timeShare } from './format'
import { shortStartEstimate, startEstimate } from './startTime'

/** Running: a small bar and "1 h 12 min of 4 h". Waiting: estimated start when Slurm gives one, else "not started". */
export function TimeUsed({ job: j }: { job: Job }) {
  if (j.state === 'PENDING') {
    const est = shortStartEstimate(j.estimated_start)
    if (!est) return <span className="text-dim">{t('clusters.jobs.timeUsed.notStarted')}</span>
    return (
      <span className="text-dim" title={t('clusters.jobs.timeUsed.estimatedTitle', { when: startEstimate(j.estimated_start) })}>
        {t('clusters.jobs.timeUsed.startsIn', { when: est })}</span>
    )
  }
  return (
    <span className="flex items-center gap-2"
      title={t('clusters.jobs.timeUsed.title', { elapsed: j.elapsed_text, limit: j.limit_text })}>
      {j.limit_seconds > 0 && <Meter value={timeShare(j)} label={t('clusters.jobs.timeUsed.meter')}
        className="w-9 shrink-0" />}
      <span>{j.elapsed_text}</span>
      <span className="text-sm text-dim @max-[820px]:hidden">
        {t('clusters.jobs.timeUsed.ofLimit', { limit: j.limit_text })}</span>
    </span>
  )
}
