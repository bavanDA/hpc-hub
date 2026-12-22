import { t } from '../../i18n'
import type { Job } from '../../types/jobs'
import { Meter } from '../ui/Meter'
import { timeShare } from './format'

/** Running: a small bar and "1 h 12 min of 4 h". Waiting: "not started" (estimated start is in its own column). */
export function TimeUsed({ job: j }: { job: Job }) {
  if (j.state === 'PENDING') {
    return <span className="text-dim">{t('clusters.jobs.timeUsed.notStarted')}</span>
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
