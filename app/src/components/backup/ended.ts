// What the end of a copy means to a person. People empty scratch on it, so "done" is said only when every file is in
// project, and else what to do first.
import { t, tn } from '../../i18n'
import type { CopyResult, Progress } from '../../types/backup'
import { count } from './format'
import { missing, notices } from './copy'

/** How many files of a copy aren't in project, of how many, and whether another copy can bring some. */
export function left(r: CopyResult) {
  const m = missing(r)
  const wrong = Math.max(m.failed + m.differ, r.mismatches)  // an older job only counted them
  const n = m.busy + m.gone + wrong
  return { n, total: r.copied_files + n, again: m.busy + wrong > 0, wrong }
}

/** Whether the job left a result: one that failed leaves none, and an unreadable one comes as empty. */
export const hasResult = (r: CopyResult | null): r is CopyResult => !!r?.verified

export function ended(p: Progress, r: CopyResult | null): { title: string; text: string; why?: string } {
  const failed = p.state === 'failed' || p.state === 'cancelled'
  if (failed || !hasResult(r)) {
    const why = failed ? p.detail.replace(/[^.!?]$/, '$&.') : ''  // rsync's words have no full stop
    return { title: t(p.state === 'cancelled' ? 'clusters.backup.notices.stopped'
      : failed ? 'clusters.backup.notices.failed' : 'clusters.backup.notices.unread'), why,
      text: t(p.again === false ? 'clusters.backup.notices.lostText' : 'clusters.backup.notices.failedText',
        { why }).trim() }
  }
  const { n, total, again } = left(r)
  if (!n) return { title: notices.done, text: notices.doneText(r.copied_files) }
  return { title: t('clusters.backup.notices.part'),
    text: tn(again ? 'clusters.backup.notices.partText' : 'clusters.backup.notices.goneText', total,
      { copied: count(r.copied_files) }) }
}

/** A line for the Slurm job of a copy that ended: Slurm calls it completed whatever was missing. */
export const jobNote = (name: string) =>
  name.startsWith('hpc-hub-backup-copy-copy-') ? t('clusters.backup.notices.job') : ''
