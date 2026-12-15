import { Check, Plus, Server } from 'lucide-react'
import { useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { shortName } from '../clusters/loginCopy'
import { ReportLink } from '../report/ReportLink'
import { Button } from '../ui/Button'
import { addServerUrl, university, type SetupStatus } from './setup'

const CARD = `relative flex flex-col items-start gap-4 rounded-2xl p-5 text-left transition-colors duration-150
  focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent`
const OFF = 'bg-card shadow-[var(--shadow-card)] hover:bg-hover'

/** The welcome's end: the clusters you picked saved, or none (Skip, or a cluster that isn't listed). addServer: the
 *  app opens on Add a server once the window reloads (App.tsx). Answers the clusters to sign in to now. */
export async function endWelcome(status: SetupStatus, picked: string[], addServer: boolean): Promise<string[]> {
  const ids = status.choices.map((c) => c.id).filter((id) => picked.includes(id))
  const s = await (ids.length ? call<SetupStatus>('setup.choose', { ids }) : call<SetupStatus>('setup.skip', {}))
  if (addServer) history.replaceState(history.state, '', addServerUrl(location.href))
  return s.chosen
}

export function Welcome({ status, onDone }: { status: SetupStatus; onDone: (chosen: string[]) => void }) {
  const [picked, setPicked] = useState<string[]>([])
  const [error, setError] = useState('')
  const end = (ids: string[], addServer = false) =>
    endWelcome(status, ids, addServer).then(onDone).catch((e: Error) => setError(e.message))
  return (
    <WelcomeView status={status} picked={picked} error={error}
      onToggle={(id) => setPicked((p) => p.includes(id) ? p.filter((x) => x !== id) : [...p, id])}
      onContinue={() => end(picked)} onSkip={() => end([])} onOther={() => end(picked, true)} />
  )
}

/** The screen itself, with no state of its own. */
export function WelcomeView({ status, picked, error, onToggle, onContinue, onSkip, onOther }: {
  status: SetupStatus; picked: string[]; error: string
  onToggle: (id: string) => void; onContinue: () => void; onSkip: () => void; onOther: () => void
}) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-8 overflow-auto p-8">
      <div className="text-center">
        <h1 className="text-2xl font-bold">{t('app.welcome.title')}</h1>
        <p className="mt-2 text-dim">{t('app.welcome.which')}</p>
      </div>
      <div className="grid w-full max-w-[640px] grid-cols-[repeat(auto-fit,minmax(180px,1fr))] gap-4">
        {status.choices.map((c) => {
          const on = picked.includes(c.id)
          const uni = university(c)
          return (
            <button key={c.id} onClick={() => onToggle(c.id)} aria-pressed={on}
              className={`${CARD} ${on ? 'bg-accent/10 ring-2 ring-accent' : OFF}`}>
              <span className={`grid size-11 place-items-center rounded-xl ${
                on ? 'bg-accent text-white' : 'bg-pill text-dim'}`}><Server size={20} /></span>
              <span>
                <span className="block text-lg font-semibold leading-tight">{uni ? shortName(c) : c.name}</span>
                <span className="block text-sm text-dim">{uni || ' '}</span>
              </span>
              <span className={`absolute right-4 top-4 grid size-6 place-items-center rounded-full border-2 transition-colors duration-150 ${
                on ? 'border-accent bg-accent text-white' : 'border-line'}`}>{on && <Check size={14} strokeWidth={3} />}</span>
            </button>
          )
        })}
        {/* not a pick: it ends the welcome (with the clusters picked, if any) and the app opens on Add a server */}
        <button onClick={onOther} className={`${CARD} ${OFF}`}>
          <span className="grid size-11 place-items-center rounded-xl bg-pill text-dim"><Plus size={20} /></span>
          <span>
            <span className="block text-lg font-semibold leading-tight">{t('app.welcome.notListed')}</span>
            <span className="block text-sm text-dim">{t('clusters.addServer.open')}</span>
          </span>
        </button>
      </div>
      {error && <p className="text-bad">{error} <ReportLink className="ml-1" error={error} /></p>}
      <div className="flex w-full max-w-[640px] items-center justify-between gap-4">
        <p className="text-sm text-dim">{t('app.welcome.later')}</p>
        <div className="flex items-center gap-2">
          <Button kind="ghost" pill onClick={onSkip}>{t('app.welcome.without')}</Button>
          <Button kind="primary" pill disabled={!picked.length} onClick={onContinue}>{t('common.continue')}</Button>
        </div>
      </div>
    </div>
  )
}
