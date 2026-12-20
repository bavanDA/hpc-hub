import { t } from '../../i18n'
import type { DetailGroup, Job } from '../../types/jobs'
import { reasonText } from './format'

const SHOWN_ON_TOP = new Set(['state', 'runTime'])

/** Which group or row it is: its id (job_text.py), or its English words from a backend before ids. */
export const isGroup = (g: DetailGroup, id: string, english: string) => g.id ? g.id === id : g.title === english
const BEFORE_IDS: Record<string, string> = { State: 'state', 'Run time': 'runTime', 'Work folder': 'workFolder' }
const rowId = (r: DetailGroup['rows'][number]) => r.id ?? BEFORE_IDS[r.label]
export const isWorkFolder = (r: DetailGroup['rows'][number]) => rowId(r) === 'workFolder'

/** The groups as the details window lists them: the job's id (and wait reason, when pending) first, the SU cost
 * with the resources, and without what the top of the window already says. */
export function detailGroups(groups: DetailGroup[], j: Job): DetailGroup[] {
  const found = groups.map((g) => ({
    ...g, title: isGroup(g, 'status', 'Status') ? '' : g.title,
    rows: [...g.rows.filter((r) => !SHOWN_ON_TOP.has(rowId(r) ?? '')),
      ...(isGroup(g, 'resources', 'Resources') && j.su ? [{ label: t('clusters.jobs.details.su'), value: j.su }] : [])],
  }))
  const id = { label: t('clusters.jobs.details.jobId'), value: j.job_id }
  const reason = j.reason ? [{ id: 'reason', label: t('clusters.jobs.details.reason'), value: reasonText(j.reason) }] : []
  if (!found.length) return [{ title: '', rows: [id, ...reason] }]
  const hasReason = found[0].rows.some((r) => rowId(r) === 'reason')
  return [{ ...found[0], rows: [id, ...(hasReason ? [] : reason), ...found[0].rows] }, ...found.slice(1)]
}
