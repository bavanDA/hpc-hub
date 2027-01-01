import { KeyRound } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { t } from '../../../i18n'
import { WorkPanel } from '../../research/WorkPanel'
import { startWork, useWork, type WorkKind } from '../../research/work'
import { Button } from '../../ui/Button'
import { useToast } from '../../useToast'
import { type GhDetails, ghGuide } from './github'

/** What to do when GitHub turns down git's sign-in: sign in with gh, right here. onSigned: then what was turned down
 * is tried again, only while this is still on screen. */
export function GhGuide({ cluster, details, onSigned }: { cluster: string; details: GhDetails; onSigned: () => void }) {
  const toast = useToast()
  const work = useWork(cluster, 'gh')
  const [installed, setInstalled] = useState(false)  // gh, just now: signing in is next
  const missing = details.gh === 'missing' && !installed
  const g = ghGuide(installed ? { ...details, gh: 'signed-out' } : details)
  const now = useRef<(() => void) | null>(null)
  useEffect(() => { now.current = onSigned; return () => { now.current = null } }, [onSigned])
  const start = (kind: WorkKind): void => { void startWork(cluster, 'gh', kind, ended, undefined, failed) }
  const ended = (kind: WorkKind) => {
    if (kind === 'install') {
      if (!now.current) return
      setInstalled(true)
      return start('signin')
    }
    if (kind !== 'signin') return
    toast(t('terminals.research.work.doneSignin', { name: 'GitHub' }))
    now.current?.()
  }
  const failed = (why: string) => { if (!now.current) toast(`GitHub: ${why}`, { kind: 'error' }) }
  return (
    <div className="mt-4 flex max-w-[620px] items-start gap-3 rounded-xl bg-inset p-4 text-sm">
      <KeyRound size={18} className="mt-0.5 shrink-0" />
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <h3 className="font-semibold">{g.title}</h3>
        {/* the panel has steps of its own */}
        {!work && <ol className="list-decimal pl-5">{g.steps.map((s) => <li key={s}>{s}</li>)}</ol>}
        {work ? <WorkPanel cluster={cluster} tool="gh" name="GitHub" place="" work={work} onAgain={start} onEnd={ended} onFail={failed} />
          : <div><Button kind="primary" onClick={() => start(missing ? 'install' : 'signin')}>{g.button}</Button></div>}
        <p className="text-dim">{g.setupGit}</p>
      </div>
    </div>
  )
}
