// Under a tool's row: how far its install, update or sign-in is, and what you do next. Never a terminal.
import { useState } from 'react'

import { t } from '../../i18n'
import { EButton } from '../e/EButton'
import { Field } from '../e/Field'
import { copyText } from '../terminals/xterm'
import { cancelWork, giveCode, openSignIn, pickWay, startWork, type Work, type WorkKind } from './work'

export function WorkPanel({ cluster, tool, name, place, work: w, onAgain, onEnd, onFail }:
  { cluster: string; tool: string; name: string; place: string; work: Work; onAgain: (kind: WorkKind) => void; onEnd: (kind: WorkKind) => void; onFail: (why: string) => void }) {
  const [details, setDetails] = useState(false)
  const [code, setCode] = useState('')
  const [copied, setCopied] = useState(false)
  const cancel = () => cancelWork(cluster, tool)
  const again = () => (w.kind === 'signout' ? startWork(cluster, tool, w.kind, onEnd, undefined, onFail) : onAgain(w.kind))
  const log = details && w.lines.length > 0 && (
    <pre className="mt-3 max-h-40 overflow-auto rounded-lg bg-inset p-3 font-mono text-xs whitespace-pre-wrap">{w.lines.join('\n')}</pre>)
  const show = w.lines.length > 0 && (
    <EButton small kind="quiet" aria-expanded={details} onClick={() => setDetails(!details)}>
      {t(details ? 'terminals.research.work.hideDetails' : 'terminals.research.work.showDetails')}</EButton>)
  const openPage = (
    <EButton small kind="primary" onClick={() => openSignIn(cluster, tool, w.url)}>{t('terminals.research.work.openPage')}</EButton>)
  const stop = <EButton small kind="quiet" onClick={cancel}>{t('terminals.research.work.cancel')}</EButton>

  if (w.step === 'ask') return (
    <div className="text-sm">
      <p>{t('terminals.research.work.signOutAsk', { name, cluster: place })}</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <EButton small kind="danger" onClick={again}>{t('terminals.research.work.signOut')}</EButton>
        <EButton small onClick={cancel}>{t('terminals.research.work.stay')}</EButton>
      </div>
    </div>
  )
  if (w.step === 'fail') return (
    <div className="text-sm" role="alert">
      <p className="font-semibold">{w.error}</p>
      {log}
      <div className="mt-3 flex flex-wrap gap-2">
        <EButton small kind="primary" onClick={again}>{t('terminals.research.work.tryAgain')}</EButton>
        {show}{stop}
      </div>
    </div>
  )
  if (w.choices?.length) return (
    <div className="text-sm">
      <p className="mb-2">{t('terminals.research.work.pickHow', { name })}</p>
      <div className="flex flex-wrap gap-2">
        {w.choices.map((c) => <EButton key={c} small onClick={() => pickWay(cluster, tool, c)}>{c}</EButton>)}{stop}</div>
    </div>
  )
  if (w.step === 'signin') return (
    <div className="text-sm">
      {w.paste ? <>
        <p className="mb-2">{t('terminals.research.work.pasteFirst', { name })}</p>
        {openPage}
        <form className="mt-3" onSubmit={(e) => { e.preventDefault(); giveCode(cluster, tool, code.trim()); setCode('') }}>
          <Field label={t('terminals.research.work.pasteThen')} value={code} onChange={(e) => setCode(e.target.value)} />
          <div className="mt-2 flex flex-wrap gap-2">
            <EButton small type="submit" disabled={!code.trim()}>{t('terminals.research.work.finish')}</EButton>{stop}</div>
        </form>
      </> : !w.code ? <>
        <p className="mb-2">{t('terminals.research.work.pageOnly', { name })}</p>
        <div className="flex flex-wrap items-center gap-2">{openPage}{stop}</div>
        {w.waiting && <p className="mt-3 text-dim" role="status">{t('terminals.research.work.waiting')}</p>}
      </> : <>
        <p className="mb-2">{t('terminals.research.work.codeFirst')}</p>
        <p className="mb-3 flex flex-wrap items-center gap-2">
          <span className="rounded-lg bg-inset px-3 py-1.5 font-mono text-lg font-semibold select-all">{w.code}</span>
          <EButton small onClick={() => void copyText(w.code).then(setCopied)}>
            {t(copied ? 'terminals.research.work.copied' : 'terminals.research.work.copy')}</EButton></p>
        <p className="mb-2">{t('terminals.research.work.codeThen', { name })}</p>
        <div className="flex flex-wrap items-center gap-2">{openPage}{stop}</div>
        <p className="mt-3 text-dim" role="status">
          {t(w.waiting ? 'terminals.research.work.waiting' : 'terminals.research.work.notices')}</p>
      </>}
    </div>
  )
  return (
    <div className="text-sm">
      <div role="progressbar" aria-label={name} aria-valuenow={w.percent < 0 ? undefined : w.percent} aria-valuemin={0} aria-valuemax={100}
        className="h-1.5 overflow-hidden rounded-full bg-inset">
        {w.percent < 0 ? <div className="h-full w-full animate-pulse rounded-full bg-accent/60" />
          : <div className="h-full rounded-full bg-accent transition-[width] duration-500" style={{ width: `${w.percent}%` }} />}
      </div>
      {log}
      <div className="mt-3 flex flex-wrap gap-2">{show}{stop}</div>
    </div>
  )
}
