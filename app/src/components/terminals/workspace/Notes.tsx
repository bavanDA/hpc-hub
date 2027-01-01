import { Check, CloudCheck, X } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t, tn } from '../../../i18n'
import { useGo } from '../../../nav'
import { clusterLabel } from '../../clusters/store'
import { Spinner } from '../../ui/Spinner'
import { chatOf, lastNode } from './picks'
import { dismissRun } from './run'
import { getStore, setStore, useStore, type Run } from './store'

/** A finished bring-back, in words: "4 sessions are back on n0057." and whether each agent got its message. */
export function backText(run: Run): string {
  const n = run.done.length
  const total = run.picks.length
  if (n < total) return t('terminals.bringBack.banner.backSome', { n, total, node: run.node })
  return !run.unsent && run.picks.some((p) => chatOf(p.session) && p.message.trim())
    ? tn('terminals.bringBack.banner.backMessaged', n, { node: run.node })
    : tn('terminals.bringBack.banner.back', n, { node: run.node })
}

function useSeconds(since: number, on: boolean) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!on) return
    const tick = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(tick)
  }, [on])
  return Math.max(0, Math.round((now - since) / 1000))
}

function Bar({ icon, children, onOk }: { icon: React.ReactNode; children: React.ReactNode; onOk?: () => void }) {
  return (
    <div role="status" className="flex min-h-11 shrink-0 items-center gap-3 border-b border-line bg-control py-1 pr-2
      pl-4 text-sm">
      {icon}<span className="min-w-0 flex-1">{children}</span>
      {onOk && <button type="button" onClick={onOk}
        className="h-8 shrink-0 rounded-md px-3 font-semibold text-dim hover:bg-hover">{t('common.ok')}</button>}
    </div>
  )
}

function RunBar({ run }: { run: Run }) {
  const secs = useSeconds(run.since, run.phase === 'wait')
  if (run.phase === 'wait') {
    if (run.picks.every((p) => p.here)) {  // no node to wait for: only for the connection
      return <Bar icon={<Spinner />}>{t('terminals.bringBack.banner.waitingHere', { cluster: clusterLabel(run.cluster) })}</Bar>
    }
    return <Bar icon={<Spinner />}>{run.job ? t('terminals.bringBack.banner.waitingJob', { job: run.job, secs })
      : t('terminals.bringBack.banner.waiting', { secs })}</Bar>
  }
  if (run.phase === 'node') {
    if (!run.node) return <Bar icon={<Spinner />}>{t('terminals.bringBack.banner.bringingHere')}</Bar>
    return <Bar icon={<Spinner />}>{t('terminals.bringBack.banner.bringing', { node: run.node,
      done: run.done.length + run.failed.length, total: run.picks.length })}</Bar>
  }
  return <Bar icon={<Check size={16} className="shrink-0" />} onOk={() => dismissRun(run.cluster)}>{backText(run)}</Bar>
}

/** Over the open tabs: a bring-back on its way or just done, and the tabs another HPC Hub kept, opened here. The
 *  second is about one cluster's tabs, so it shows over those only. cluster: the one of the tab you see; null: a page
 *  that lists every cluster (the phone's). */
export function BringBackBanners({ cluster }: { cluster: string | null }) {
  const { runs, elsewhere } = useStore()
  return (
    <>
      {Object.values(runs).map((run) => <RunBar key={run.cluster} run={run} />)}
      {Object.keys(elsewhere).filter((c) => elsewhere[c] && (cluster === null || c === cluster)).map((c) => (
        <Bar key={`e-${c}`} icon={<CloudCheck size={16} className="shrink-0 text-dim" />}
          onOk={() => setStore({ elsewhere: { ...getStore().elsewhere, [c]: false } })}>
          {t('terminals.bringBack.banner.elsewhere', { cluster: clusterLabel(c) })}</Bar>
      ))}
    </>
  )
}

/** The tag by a cluster's name in Sessions once its kept tabs opened here from another HPC Hub. */
export function SameTag({ cluster }: { cluster: string }) {
  const { elsewhere } = useStore()
  if (!elsewhere[cluster]) return null
  return <span className="ml-auto inline-flex items-center gap-1 font-medium tracking-normal whitespace-nowrap
    normal-case"><CloudCheck size={13} />{t('terminals.bringBack.sameEverywhere')}</span>
}

/** Under a cluster card's node line: the sessions that died with the last node (while there's no node), or the
 *  bring-back on its way, or done with a way to them. */
export function ClusterBringNote({ cluster, node }: { cluster: string; node: string }) {
  const { spaces, runs } = useStore()
  const go = useGo()
  const run = runs[cluster]
  const w = spaces[cluster]
  const box = 'ml-8 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-dim'
  if (run?.phase === 'node') {
    return <p className={box}><Spinner size={14} />{t('terminals.bringBack.cardNote.bringing',
      { done: run.done.length + run.failed.length, total: run.picks.length })}</p>
  }
  if (run?.phase === 'done') {
    return (
      <p className={box}><Check size={14} className="shrink-0" /><span>{backText(run)}</span>
        <button type="button" onClick={() => go('terminals')} className="font-semibold text-text underline
          underline-offset-2">{t('terminals.bringBack.cardNote.open')}</button>
        <button type="button" aria-label={t('common.close')} onClick={() => dismissRun(cluster)}
          className="grid size-6 place-items-center rounded hover:bg-hover"><X size={14} /></button></p>
    )
  }
  if (run?.phase === 'wait') {
    return <p className={box}>{run.picks.every((p) => p.here)
      ? t('terminals.bringBack.banner.waitingHere', { cluster: clusterLabel(cluster) })
      : tn('terminals.bringBack.cardNote.waiting', run.picks.length)}</p>
  }
  if (node || !w?.offered.length) return null
  const last = lastNode(w)
  const one = w.offered.length === 1
  return (
    <p className={box}>
      <span className="inline-flex items-center gap-1.5 font-semibold whitespace-nowrap text-bad">
        <span className="size-[7px] rounded-full bg-current" />{tn('terminals.bringBack.cardNote.gone', w.offered.length)}</span>
      <span>{one
        ? last.node ? t('terminals.bringBack.cardNote.ranOnOne', { node: last.node }) : t('terminals.bringBack.cardNote.getNodeOne')
        : last.node ? t('terminals.bringBack.cardNote.ranOn', { node: last.node }) : t('terminals.bringBack.cardNote.getNode')}</span>
    </p>
  )
}
