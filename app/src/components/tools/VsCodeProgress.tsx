// The VS Code job's steps, live: the queue, starting, the GitHub code to type, VS Code installing on the node and
// running, with what went wrong, Open, Show log and Stop. VsCodeDialog shows it once there is a job.
import { Check, Copy, ExternalLink, Square, TerminalSquare, TriangleAlert } from 'lucide-react'
import { useState, type ReactNode } from 'react'

import { t, tx, type TextKey } from '../../i18n'
import { useGo } from '../../nav'
import type { Target, VsStatus } from '../../types/tools'
import { openLink } from '../app/openLink'
import { startEstimate } from '../jobs/startTime'
import { EButton } from '../e/EButton'
import { List } from '../e/List'
import { ReportLink } from '../report/ReportLink'
import { copyText } from '../terminals/xterm'
import { Spinner } from '../ui/Spinner'
import { sayStopFailed } from '../stopFailed'
import { useToast } from '../useToast'
import { openTunnel, showLog, stopVscode, type VsWatch } from './run'


export function Problem({ text, tail, action }: { text: string; tail?: string[]; action?: ReactNode }) {
  return (
    <div role="alert" className="mx-5 mt-3 rounded-lg bg-bad-bg px-4 py-3 text-bad">
      <div className="flex items-start gap-2 font-semibold"><TriangleAlert size={18} className="mt-0.5 shrink-0" />
        <span className="flex-1">{text}</span></div>
      {tail && tail.length > 0 && (
        <pre className="mt-2 max-h-40 overflow-auto rounded-md bg-window p-2 font-mono text-xs whitespace-pre-wrap
          text-text">{tail.join('\n')}</pre>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-2">{action}<ReportLink className="text-sm" error={text} /></div>
    </div>
  )
}

/** No VS Code job yet: the folder, where it opens, and the node it asks for. */

type StepState = 'done' | 'now' | 'todo' | 'bad'

function Step({ state, title, sub, children }:
  { state: StepState; title: string; sub?: ReactNode; children?: ReactNode }) {
  const mark = {
    done: <span className="grid size-6 place-items-center rounded-full bg-ok-bg text-ok"><Check size={14} /></span>,
    now: <span className="grid size-6 place-items-center"><Spinner size={18} /></span>,
    todo: <span className="block size-6 rounded-full border-2 border-line-strong" />,
    bad: <span className="grid size-6 place-items-center rounded-full bg-bad-bg text-bad"><TriangleAlert size={13} /></span>,
  }[state]
  return (
    <div className="flex gap-3 px-4 py-3">
      <div className="shrink-0 pt-0.5">{mark}</div>
      <div className="min-w-0 flex-1">
        <div className={state === 'todo' ? 'text-dim' : 'font-semibold'}>{title}</div>
        {sub && <div className="text-sm text-dim">{sub}</div>}
        {children}
      </div>
    </div>
  )
}

const ORDER = ['queued', 'starting', 'login', 'ready'] as const

const when = (start: string) => startEstimate(start)

// Slurm's reason for the wait, in words
const WAIT: Record<string, TextKey> = { Priority: 'terminals.tools.vscode.waitPriority', Resources: 'terminals.tools.vscode.waitResources' }

/** The job's steps, live, with the GitHub code to type when it asks, and Open, Show log and Stop. */
export function Progress({ w, onNew, onClose }: { w: VsWatch; onNew: () => void; onClose: () => void }) {
  const go = useGo()
  const toast = useToast()
  const [stopping, setStopping] = useState<'ask' | 'busy' | ''>('')
  const st: VsStatus | null = w.status
  const phase = st?.phase
  const at = phase && phase !== 'ended' ? ORDER.indexOf(phase) : -1
  const past = (p: typeof ORDER[number]): StepState =>
    at > ORDER.indexOf(p) ? 'done' : at === ORDER.indexOf(p) ? 'now' : 'todo'
  const ended = phase === 'ended'
  const where = w.target === 'desktop' ? t('terminals.tools.vscode.theApp') : t('terminals.tools.vscode.theBrowser')
  const other: Target = w.target === 'desktop' ? 'browser' : 'desktop'

  /** A stop that failed leaves the window as it is (the job may still run) and says so, with Try again. */
  function stopFailed(e: unknown, again: () => unknown) {
    sayStopFailed(toast, e, again, () =>
      toast(t('terminals.tools.vscode.couldNotStop', { job: w.job, error: (e as Error).message }), { kind: 'error' }))
    setStopping('')
  }

  async function stop() {
    setStopping('busy')
    try {
      await stopVscode(w.cluster, w.job)
      toast(t('terminals.tools.vscode.stopped', { job: w.job }))
      onClose()
    } catch (e) {
      stopFailed(e, stop)
    }
  }

  /** A job that can never start: stop it, and the form comes back to pick another queue or priority. */
  async function stopAndChange() {
    setStopping('busy')
    try {
      await stopVscode(w.cluster, w.job)  // forgets the watch, so the window shows the form again
      onNew()
    } catch (e) {
      stopFailed(e, stopAndChange)
    }
  }

  const queued = st?.reason
    ? t('terminals.tools.vscode.inQueueWhy', { why: Object.hasOwn(WAIT, st.reason) ? t(WAIT[st.reason]) : st.reason }) : t('terminals.tools.vscode.inQueue')
  const ready = phase === 'ready' && st
  return <>
    {w.error && <Problem text={w.error} />}
    {ended && st && <Problem text={st.problem} tail={st.tail}
      action={<EButton small icon={TerminalSquare} onClick={() => showLog(w.cluster, st.follow, go)}>
        {t('terminals.tools.vscode.showWholeLog')}</EButton>} />}
    {!ended && st?.stuck && <Problem text={t('terminals.tools.vscode.waitForever', { problem: st.problem })}
      action={<EButton small kind="primary" disabled={stopping === 'busy'} onClick={stopAndChange}>
        {stopping === 'busy' ? t('terminals.tools.vscode.stopping') : t('terminals.tools.vscode.stopAndChange')}</EButton>} />}
    {!ended && st?.problem && !st.stuck && <Problem text={t('terminals.tools.vscode.mayBeStuck', { problem: st.problem })} tail={st.tail} />}
    <div className="pt-3">
      <List>
        <Step state="done" title={t('terminals.tools.vscode.submitted', { job: w.job })} sub={t('terminals.tools.vscode.opensIn', { folder: w.folder || '~', where })} />
        {!ended && <>
          <Step state={!st ? 'now' : st.stuck ? 'bad' : past('queued')} title={t('terminals.tools.vscode.waitingNode')}
            sub={!st ? t('terminals.tools.vscode.checking') : phase === 'queued'
              ? (st.start ? t('terminals.tools.vscode.queuedStart', { queued, when: when(st.start) }) : t('terminals.tools.vscode.queued', { queued }))
              : st.node ? t('terminals.tools.vscode.runningOn', { node: st.node }) : undefined} />
          <Step state={past('starting')} title={t('terminals.tools.vscode.startingTunnel')}
            sub={phase === 'starting' ? t('terminals.tools.vscode.gettingReady') : undefined} />
          {(w.signedIn || phase === 'login') && (
            <Step state={past('login')} title={t('terminals.tools.vscode.signIn')}
              sub={phase === 'login' ? t('terminals.tools.vscode.signInWhy') : t('terminals.tools.vscode.signedIn')}>
              {phase === 'login' && st?.device && <DeviceCode device={st.device} />}
            </Step>
          )}
          <Step state={phase !== 'ready' ? 'todo' : st?.installing ? 'now' : 'done'}
            title={phase !== 'ready' ? t('terminals.tools.vscode.openIn', { where }) : st?.installing ? t('terminals.tools.vscode.installing')
              : st?.server ? t('terminals.tools.vscode.running') : t('terminals.tools.vscode.openedIn', { where })}
            sub={!ready ? undefined : st.installing ? t('terminals.tools.vscode.installingNote')
              : st.server ? t('terminals.tools.vscode.tunnelRunning', { tunnel: st.tunnel })
              : w.target === 'desktop' ? t('terminals.tools.vscode.tunnelApp', { tunnel: st.tunnel })
                : t('terminals.tools.vscode.tunnelBrowser', { tunnel: st.tunnel })} />
        </>}
      </List>
    </div>
    {w.web && <p className="px-5 pt-3 text-sm text-dim">{tx('terminals.tools.vscode.webAt', { link: <button type="button"
      className="text-accent underline" onClick={() => openLink(w.web)}>{w.web}</button> })}</p>}
    <div className="flex flex-wrap items-center gap-2 px-5 pt-3">
      {st && <EButton kind="quiet" small icon={TerminalSquare} onClick={() => showLog(w.cluster, st.follow, go)}>
        {t('terminals.tools.vscode.showLog')}</EButton>}
      {!ended && (stopping === 'ask'
        ? <><span className="text-sm font-semibold">{t('terminals.tools.vscode.stopAsk', { job: w.job })}</span>
          <EButton small onClick={() => setStopping('')}>{t('terminals.tools.vscode.keepIt')}</EButton>
          <EButton small kind="danger" onClick={stop}>{t('terminals.tools.vscode.stop')}</EButton></>
        : <EButton kind="quiet" small icon={Square} disabled={stopping === 'busy'} onClick={() => setStopping('ask')}>
          {stopping === 'busy' ? t('terminals.tools.vscode.stopping') : t('terminals.tools.vscode.stopJob')}</EButton>)}
    </div>
    <div className="flex flex-wrap items-center justify-end gap-2 px-5 pt-2 pb-3">
      {ended ? <EButton kind="primary" onClick={onNew}>{t('terminals.tools.vscode.startNew')}</EButton>
        : ready ? <>
          <EButton onClick={() => openTunnel(st.tunnel, w.folder || st.home, other)}>
            {other === 'browser' ? t('terminals.tools.vscode.openInBrowser') : t('terminals.tools.vscode.openInApp')}</EButton>
          <EButton kind="primary" icon={ExternalLink} onClick={() => openTunnel(st.tunnel, w.folder || st.home, w.target)}>
            {t('terminals.tools.vscode.openAgain')}</EButton></>
        : !st?.stuck && <EButton kind="primary" onClick={onClose}>{t('terminals.tools.vscode.background')}</EButton>}
    </div>
  </>
}

/** The code to type on github.com/login/device, big, with Copy and Open. */
function DeviceCode({ device }: { device: { url: string; code: string } }) {
  const [copied, setCopied] = useState(false)
  const copy = () => copyText(device.code).then(setCopied)
  return (
    <div className="mt-2 flex flex-col gap-3 rounded-lg bg-pill p-4">
      <ol className="list-decimal pl-5 text-sm">
        <li>{t('terminals.tools.vscode.codeStep1')}</li>
        <li>{t('terminals.tools.vscode.codeStep2')}</li>
        <li>{t('terminals.tools.vscode.codeStep3')}</li>
      </ol>
      <div className="flex flex-wrap items-center gap-2">
        <code className="rounded-lg bg-window px-4 py-2 font-mono text-2xl font-semibold tracking-[0.2em] select-all">
          {device.code || '…'}</code>
        <EButton icon={copied ? Check : Copy} disabled={!device.code} onClick={copy}>{copied ? t('common.copied') : t('common.copy')}</EButton>
        <EButton kind="primary" icon={ExternalLink} onClick={() => { copy(); openLink(device.url) }}>{t('terminals.tools.vscode.openGitHub')}</EButton>
      </div>
    </div>
  )
}
