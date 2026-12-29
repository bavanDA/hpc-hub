import { ArrowUp, FileText, RefreshCw, ShieldCheck } from 'lucide-react'
import { type ReactNode, useEffect, useMemo, useState } from 'react'

import { t, tn } from '../../../../i18n'
import type { Pick, PushWhere, Step, SyncState } from '../../../../types/history'
import { Button } from '../../../ui/Button'
import { Steps } from '../branches/Steps'
import { pickLabel, spotKey } from './picks'
import { SpotView } from './SpotView'
import { pausedSteps } from './steps'

type Props = {
  push: boolean
  steps: Step[]
  running: boolean
  paused: SyncState | null
  error: string
  guide?: ReactNode  // under the error: what to do about it (GitHub turned down the sign-in: sign in with gh)
  where?: PushWhere | null  // the push asks which branch it goes to
  onWhere: (to: 'own' | 'upstream') => void
  busy: boolean
  onStop: () => void
  onContinue: (picks: Record<string, Pick[]>) => void
  onRetry: () => void
  onOpen: (path: string, line: number) => void
}


export function PushView({ push, steps, running, paused, error, guide, where, onWhere, busy, onStop, onContinue, onRetry,
  onOpen }: Props) {
  const [picks, setPicks] = useState<Record<string, Pick>>({})
  const [at, setAt] = useState(0)
  const spots = useMemo(() => paused?.spots ?? [], [paused])
  useEffect(() => { setPicks({}); setAt(0) }, [spots])
  const theirs = spots[0]?.theirs_commit?.author || paused?.pulled_by || 'origin'
  const settled = spots.every((s) => picks[spotKey(s)])  // none left: it was cut off, or you settled them in the editor
  const todo = paused ? (paused.stage === 'pull'
    ? [...(push ? [tn('latex.history.pushView.pushYour', Math.max(1, paused.pushed || 1))] : []),
      ...(paused.changes ? [t('latex.history.pushView.bringBack')] : [])] : []) : []
  const pulledLabel = paused?.pulled ? (paused.pulled_by ? tn('latex.history.pushView.pulledBy', paused.pulled, { by: paused.pulled_by })
    : tn('latex.history.pushView.pulled', paused.pulled)) : ''
  const shownSteps = paused ? pausedSteps(steps, pulledLabel) : steps
  const stopLabel = paused && spots.length ? tn('latex.history.pushView.bothChanged', spots.length, { theirs }) : undefined
  const continueAll = () => {
    const byFile: Record<string, Pick[]> = {}
    for (const s of spots) (byFile[s.path] ??= [])[s.index] = picks[spotKey(s)]
    onContinue(byFile)
  }
  const spot = spots[at]
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="flex items-center gap-3 px-6 pt-5">
        {push ? <ArrowUp size={20} /> : <RefreshCw size={18} />}
        <h2 className="min-w-0 flex-1 text-xl font-semibold">
          {push ? t('latex.history.pushView.pushTitle') : t('latex.history.pushView.pullTitle')}</h2>
        {(paused || error) && <Button kind="ghost" onClick={onStop} disabled={busy}>
          {t('latex.history.pushView.stop')}</Button>}
        {paused && <Button kind="primary" onClick={continueAll} disabled={!settled || busy}>
          {push ? <><ArrowUp size={15} /> {t('latex.history.pushView.continuePush')}</> : t('common.continue')}</Button>}
        {error && !paused && !where && <Button kind="primary" onClick={onRetry} disabled={busy}>{t('common.retry')}</Button>}
      </div>
      <p className="max-w-[760px] px-6 pt-2 text-dim">
        {push ? t('latex.history.pushView.pushIntro') : t('latex.history.pushView.pullIntro')}
        {paused ? ` ${spots.length ? tn('latex.history.pushView.spotsNeed', spots.length) : t('latex.history.pushView.cut')}` : ''}
        {paused?.stage === 'pull' && push ? ` ${t('latex.history.pushView.notPushed')}` : ''}
        {paused?.stage === 'back' ? ` ${push && paused.pushed > 0 && !paused.push_error ? t('latex.history.pushView.pushedBack')
          : t('latex.history.pushView.aboutChanges')}` : ''}</p>
      <div className="max-w-[620px] px-6 pt-4">
        <Steps steps={shownSteps} todo={running ? [] : todo} stopped={stopLabel} />
        {running && !steps.length && <p className="text-dim">
          {push ? t('latex.history.pushView.startingPush') : t('latex.history.pushView.startingUpdate')}</p>}
        {paused?.push_error && <p className="mt-3 text-bad">{paused.push_error}</p>}
        {error && <p className={`mt-3 ${where ? '' : 'text-bad'}`}>{error}</p>}
        {where && <div className="mt-3 flex flex-wrap gap-2">
          <Button kind="primary" onClick={() => onWhere('own')} disabled={busy}>
            {t('latex.history.pushView.toOwn', { branch: where.branch })}</Button>
          <Button onClick={() => onWhere('upstream')} disabled={busy}>
            {t('latex.history.pushView.toUpstream', { target: where.target })}</Button>
        </div>}
      </div>
      {error && guide && <div className="px-6">{guide}</div>}
      {spot && (
        <div className="mt-5 border-t border-line px-6 pt-5 pb-8">
          <div className="flex items-center gap-2 text-sm">
            <span className="font-mono font-semibold">{spot.path}</span>
            <span className="text-dim">{spot.whole ? t('latex.history.pushView.spotOf', { at: at + 1, total: spots.length }) : picks[spotKey(spot)]
              ? t('latex.history.pushView.spotPicked', { line: spot.line, at: at + 1, total: spots.length,
                pick: pickLabel(picks[spotKey(spot)].take, theirs) })
              : t('latex.history.pushView.spotAt', { line: spot.line, at: at + 1, total: spots.length })}</span>
            <span className="flex-1" />
            {spots.length > 1 && <>
              <Button size="sm" kind="ghost" disabled={at === 0} onClick={() => setAt(at - 1)}>
                {t('latex.history.pushView.previous')}</Button>
              <Button size="sm" kind="ghost" disabled={at === spots.length - 1} onClick={() => setAt(at + 1)}>
                {t('latex.history.pushView.next')}</Button>
            </>}
            {!spot.whole && <button onClick={() => onOpen(spot.path, spot.line)}
              className="flex h-8 items-center gap-1.5 rounded-md px-2 font-semibold hover:bg-hover">
              <FileText size={14} /> {t('latex.history.pushView.openEditor')}</button>}
          </div>
          <SpotView spot={spot} theirs={theirs} pick={picks[spotKey(spot)]}
            onPick={(p) => setPicks({ ...picks, [spotKey(spot)]: p })} />
          <div className="mt-6 flex max-w-[880px] items-start gap-3 rounded-xl bg-inset p-4 text-sm">
            <ShieldCheck size={18} className="mt-0.5 shrink-0" />
            <span>{paused && paused.changes > 0
              ? `${tn('latex.history.pushView.safe', paused.changes)} `
              : ''}{paused?.stage === 'back'
              ? t('latex.history.pushView.stopBack')
              : t('latex.history.pushView.stopPull')}</span>
          </div>
        </div>
      )}
    </div>
  )
}
