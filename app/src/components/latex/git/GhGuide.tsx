import { KeyRound } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { t } from '../../../i18n'
import { WorkPanel } from '../../research/WorkPanel'
import { startWork, useSignIns, useWork, type WorkKind } from '../../research/work'
import { Button } from '../../ui/Button'
import { useToast } from '../../useToast'
import { type GhDetails, ghGuide } from './github'

/** What to do when GitHub turns down git's sign-in: sign in with gh, right here. onSigned: then what was turned down
 * is tried again by itself while this is in view (shown), whoever began the sign-in; else a button offers it. */
export function GhGuide({ cluster, details, shown = true, onSigned }:
  { cluster: string; details: GhDetails; shown?: boolean; onSigned: () => void }) {
  const toast = useToast()
  const begun = useWork(cluster, 'gh')
  const work = begun?.kind === 'signout' ? null : begun  // the Tools window's own question
  const signIns = useSignIns(cluster, 'gh')
  const [before] = useState(signIns)
  const [installed, setInstalled] = useState(false)
  if (work?.kind === 'signin' && !installed) setInstalled(true)  // an install goes on to the sign-in
  const signed = signIns > before
  const g = ghGuide(installed && details.gh === 'missing' ? { ...details, gh: 'signed-out' } : details)

  const here = useRef(true)
  useEffect(() => { here.current = true; return () => { here.current = false } }, [])
  const seen = useRef(signIns)
  useEffect(() => {
    if (seen.current === signIns) return
    seen.current = signIns
    if (shown) onSigned()
  }, [signIns, shown, onSigned])

  const ended = (kind: WorkKind) => { if (kind === 'signin') toast(t('terminals.research.work.doneSignin', { name: 'GitHub' })) }
  const failed = (why: string) => { if (!here.current) toast(`GitHub: ${why}`, { kind: 'error' }) }
  const start = (kind: WorkKind) => startWork(cluster, 'gh', kind, ended, undefined, failed)
  const missing = details.gh === 'missing' && !installed
  return (
    <div className="mt-4 flex max-w-[620px] items-start gap-3 rounded-xl bg-inset p-4 text-sm">
      <KeyRound size={18} className="mt-0.5 shrink-0" />
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        {signed && !work ? <>
          <h3 className="font-semibold">{t('latex.git.github.signedIn')}</h3>
          <div><Button kind="primary" onClick={onSigned}>{t('latex.git.github.again')}</Button></div>
        </> : <>
          <h3 className="font-semibold">{g.title}</h3>
          {/* the panel has steps of its own */}
          {!work && <ol className="list-decimal pl-5">{g.steps.map((s) => <li key={s}>{s}</li>)}</ol>}
          {work ? <WorkPanel cluster={cluster} tool="gh" name="GitHub" place="" work={work} onAgain={start} onEnd={ended} onFail={failed} />
            : <div><Button kind="primary" onClick={() => start(missing ? 'install' : 'signin')}>{g.button}</Button></div>}
          <p className="text-dim">{g.setupGit}</p>
        </>}
      </div>
    </div>
  )
}
