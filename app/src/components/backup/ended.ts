// What the end of a copy means to a person. People empty scratch on it, so "done" is said only when every file is in
// project, and else what to do first.
import { t, tn } from '../../i18n'
import type { CopyResult, Progress } from '../../types/backup'
import { count } from './format'
import { done, missing, notices } from './copy'

/** How many files of a copy aren't in project, of how many, and whether another copy can bring some. */
export function left(r: CopyResult) {
  const m = missing(r)
  const wrong = Math.max(m.failed + m.differ, r.mismatches)  // an older job only counted them
  const n = m.busy + m.gone + wrong
  return { n, total: r.copied_files + n, again: m.busy + wrong > 0, wrong }
}

/** What the check behind a copy didn't see of scratch, in words, and what to do first; '' and '' when it saw all of it.
 *  Then nothing says that the backup is done: files that were on no list can be only in scratch. */
export function notSeen(r: CopyResult): { why: string; first: string; check: boolean } {
  if (r.unseen === 'old') {
    return { why: t('clusters.backup.done.old'), first: t('clusters.backup.done.othersFirst'), check: false }
  }
  if (r.unseen === '') return { why: '', first: '', check: false }
  return { why: t(r.unseen ? 'clusters.backup.done.part' : 'clusters.backup.done.notNoted'),
    first: t('clusters.backup.done.checkFirst'), check: true }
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
  if (!n) {
    const { why, first } = notSeen(r)
    const unread = r.unread_count ?? 0
    if (!why && !unread && r.copied_files) return { title: notices.done, text: notices.doneText(r.copied_files) }
    const said = [why, first, unread ? done.unread(unread) : ''].filter(Boolean).join(' ')
    return { title: t(r.unseen || unread ? 'clusters.backup.notices.part' : 'clusters.backup.notices.copied'),
      text: `${done.some(r.copied_files)} ${said}`.trim() }
  }
  return { title: t('clusters.backup.notices.part'),
    text: tn(again ? 'clusters.backup.notices.partText' : 'clusters.backup.notices.goneText', total,
      { copied: count(r.copied_files) }) }
}

/** A line for the Slurm job of a copy that ended: Slurm calls it completed whatever was missing. */
export const jobNote = (name: string) =>
  name.startsWith('hpc-hub-backup-copy-copy-') ? t('clusters.backup.notices.job') : ''
