import { t, tn } from '../../../i18n'
import type { SwitchDone, SyncDone, SyncState } from '../../../types/history'

export function switchSteps(changes: number, remotes: number, files: number): string[] {
  return [...(changes ? [tn('latex.history.jobText.safeCopy', changes)] : []),
    ...(remotes ? [t('latex.history.jobText.gotLatest')] : []), tn('latex.history.jobText.updating', files),
    t('latex.history.jobText.rebuild')]
}

export function switchedText(target: string, r: SwitchDone): string {
  const along = r.brought ? tn('latex.history.jobText.cameAlong', r.brought)
    : r.kept ? t('latex.history.jobText.waitOn', { branch: r.from }) : ''
  const back = r.back === 'back' ? t('latex.history.jobText.back') : r.back === 'kept' ? t('latex.history.jobText.clash') : ''
  return [t('latex.history.jobText.nowOn', { branch: target }), along, back].filter(Boolean).join(' ')
}

export function syncedText(r: SyncDone): string {
  const said = cameText(r)
  return r.written ? t('latex.history.jobText.alsoWritten', { done: said.replace(/\.$/, ''), version: r.written }) : said
}

function cameText(r: SyncDone): string {
  const done = r.push ? (r.pushed ? tn('latex.history.jobText.pushed', r.pushed) : t('latex.history.jobText.nothingToPush'))
    : (r.pulled ? tn('latex.history.jobText.got', r.pulled) : t('latex.history.jobText.upToDate'))
  if (r.kept) return tn('latex.history.jobText.changesKept', r.kept, { done, version: r.version })
  return r.back ? tn('latex.history.jobText.changesBack', r.back, { done }) : done
}

export function busyLabel(switching: string | null, run: { push: boolean; error: string } | null,
  paused: SyncState | null): { label: string } | null {
  return switching !== null ? { label: t('latex.history.jobText.switchingTo', { branch: switching }) }
    : run && !paused && !run.error ? { label: run.push ? t('latex.history.jobText.pushing') : t('latex.history.jobText.gettingLatest') }
    : paused && !paused.spots.length ? { label: run?.push ? t('latex.history.jobText.pushCut') : t('latex.history.jobText.updateCut') }
    : paused ? { label: tn(run?.push ? 'latex.history.jobText.pushPaused' : 'latex.history.jobText.updatePaused',
      paused.spots.length) } : null
}
