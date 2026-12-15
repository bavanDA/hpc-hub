// The chat's Turbo window (owner, 2026-12-08): every cluster HPC Hub knows, for the chat's project. Tick the ones
// to use, put them in order, and see where the project goes, the account billed with its SUs, the queue and the QoS on
// each, the SU cap on each (owner, 2026-12-13: only SU the run really spent count), and Jobs here on each (owner,
// 2026-12-13: off, the cluster stays in the run, with the project or the agent, but no job goes there). One of them runs the agent (owner, 2026-12-12: no core for a watcher on every cluster). "Use these" keeps the picks (multirun.save_picks) and sends them into the chat in one line the
// hpchub skill reads; `hpchub clusters` hands the agent the same picks.
import { ChevronDown, ChevronUp, FolderOpen } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { Cluster, Session } from '../../types/clusters'
import type { Picker, PickRow, SuLeft } from '../../types/multirun'
import { NotConnected } from '../clusters/NotConnected'
import { noSlurm } from '../clusters/server'
import { clusterSnapshot, useClusters } from '../clusters/store'
import { EButton } from '../e/EButton'
import { EDialog } from '../e/EDialog'
import { BOX } from '../e/styles'
import { FolderPicker } from '../projects/FolderPicker'
import { Spinner } from '../ui/Spinner'
import { n } from '../usage/format'
import { Pill } from '../ui/Pill'
import { accountOf, agentRow, biggest, capText, merged, moved, noJobsAnywhere, parseCap, picked, qosChoices, withAccount, withAgent, withQueue } from './picks'

type Props = { cluster: string; folder: string; onClose: () => void; onSend: (message: string) => void }

export function RunClustersDialog({ cluster, folder, onClose, onSend }: Props) {
  const { clusters, sessions } = useClusters()
  const [rows, setRows] = useState<PickRow[] | null>(null)
  const [project, setProject] = useState('')
  const [error, setError] = useState('')
  const [su, setSu] = useState<Record<string, Record<string, SuLeft>>>({})
  const [browse, setBrowse] = useState<PickRow | null>(null)
  const [saving, setSaving] = useState(false)
  const [caps, setCaps] = useState<Record<string, string>>({})  // an SU cap as typed, by cluster id
  const asked = useRef(new Set<string>())  // the clusters whose SUs were asked for
  // read again when a cluster connects or drops (its Connect button is in its row)
  const up = Object.values(sessions).filter((s) => s.connected).map((s) => s.id).sort().join(',')

  useEffect(() => {
    let live = true
    call<Picker>('multirun.picker', { cluster, folder })
      .then((p) => {
        if (!live) return
        // a server you added without Slurm takes no jobs from a run (yet)
        const { clusters: all, sessions: now } = clusterSnapshot()
        const rows = p.rows.filter((r) => !noSlurm(all?.find((c) => c.id === r.id), now[r.id]))
        setProject(p.project); setRows((old) => (old ? merged(old, rows) : rows)); setError('')
      })
      .catch((e: Error) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [cluster, folder, up])

  useEffect(() => {
    for (const r of rows ?? []) {
      if (!r.connected || !r.known || asked.current.has(r.id)) continue
      asked.current.add(r.id)
      call<{ accounts: Record<string, SuLeft> }>('multirun.su', { cluster: r.id })
        .then((got) => setSu((s) => ({ ...s, [r.id]: got.accounts })))
        .catch(() => asked.current.delete(r.id))  // quiet: SUs are shown where known; asked again on the next read
    }
  }, [rows])

  const change = (id: string, fn: (r: PickRow) => PickRow) => setRows((rs) => rs && rs.map((r) => (r.id === id ? fn(r) : r)))
  const chosen = rows ? picked(rows) : []
  const boss = rows ? agentRow(rows) : undefined
  const capOf = (r: PickRow) => caps[r.id] ?? capText(r.su_cap)
  // a used cluster with a cap that isn't a whole number: nothing goes until it is
  const badCap = !!rows?.some((r) => (r.use || r.here) && r.connected && parseCap(capOf(r)) === 'bad')
  const allOff = !!rows && noJobsAnywhere(rows)  // Jobs here off on every ticked cluster: nothing goes until one is on
  const typeCap = (id: string, text: string) => {
    setCaps((c) => ({ ...c, [id]: text }))
    const cap = parseCap(text)
    if (cap !== 'bad') change(id, (x) => ({ ...x, su_cap: cap }))
  }
  const use = () => {
    setSaving(true)
    call<{ message: string }>('multirun.save_picks', { cluster, folder, picked: chosen })
      .then((r) => { onSend(r.message); onClose() })
      .catch((e: Error) => { setError(e.message); setSaving(false) })
  }

  return (
    <EDialog title={t('terminals.chat.runClusters.title')} width={860} onClose={onClose} actions={<>
      <span className="flex-1" />
      <EButton onClick={onClose}>{t('common.cancel')}</EButton>
      <EButton kind="primary" disabled={!chosen.length || saving || badCap || allOff}
        title={!chosen.length ? t('terminals.chat.runClusters.pickOne') : allOff ? t('terminals.chat.runClusters.allOff') : undefined}
        onClick={use}>{saving && <Spinner size={14} />}{t('terminals.chat.runClusters.useThese')}</EButton>
    </>}>
      <div className="px-5 pb-3 text-sm text-dim">
        {project && <p className="pb-1 font-semibold text-text">{t('terminals.chat.runClusters.project', { project })}
          <span className="ml-2 font-mono font-normal text-dim">{folder}</span></p>}
        <p>{t('terminals.chat.runClusters.intro')}</p>
      </div>
      {error && <p className="px-5 pb-3 text-sm text-bad">{t('terminals.chat.runClusters.couldNotLoad', { error })}</p>}
      {boss && rows && <div className="mx-5 mb-3 flex flex-wrap items-center gap-x-2.5 gap-y-1.5 rounded-xl border border-line-strong px-3 py-2.5">
        <b className="text-sm font-semibold">{t('terminals.chat.runClusters.agent')}</b>
        <span className="w-32"><Select label={t('terminals.chat.runClusters.agent')} value={boss.agent || 'claude'}
          options={[['claude', t('terminals.chat.runClusters.claude')], ['codex', t('terminals.chat.runClusters.codex')]]}
          onChange={(v) => setRows(withAgent(rows, boss.id, v as PickRow['agent']))} /></span>
        <span className="text-sm">{t('terminals.chat.runClusters.agentOn')}</span>
        <span className="w-48"><Select label={t('terminals.chat.runClusters.agentCluster')} value={boss.id}
          options={rows.filter((r) => r.use || r.here).map((r) => [r.id, r.name] as const)}
          onChange={(v) => setRows(withAgent(rows, v, boss.agent || 'claude'))} /></span>
        <span className="basis-full text-sm text-dim">{t('terminals.chat.runClusters.agentLine', { cluster: boss.name })}</span>
      </div>}
      {!rows ? !error && <div className="grid place-items-center py-8"><Spinner /></div> : (
        <ol className="flex flex-col gap-2 px-5">
          {rows.map((r, i) => (
            <ClusterRow key={r.id} r={r} boss={r === boss} first={i === 0} last={i === rows.length - 1} su={su[r.id]}
              cap={capOf(r)} onCap={(text) => typeCap(r.id, text)}
              cluster={clusters?.find((c) => c.id === r.id)} session={sessions[r.id]}
              onChange={(fn) => change(r.id, fn)} onMove={(by) => setRows((rs) => rs && moved(rs, i, by))}
              onBrowse={() => setBrowse(r)} />
          ))}
        </ol>
      )}
      {allOff && <p className="px-5 pt-3 text-sm text-bad">{t('terminals.chat.runClusters.allOff')}</p>}
      {browse && <FolderPicker cluster={{ id: browse.id, name: browse.name, connected: true }}
        start={browse.folder} onClose={() => setBrowse(null)}
        onPick={(path) => { change(browse.id, (x) => ({ ...x, folder: path })); setBrowse(null) }} />}
    </EDialog>
  )
}

const SELECT = `h-9 appearance-none pr-8 text-sm ${BOX}`

function Select({ label, value, options, onChange, disabled }: { label: string; value: string
  options: readonly (readonly [string, string])[]; onChange: (v: string) => void; disabled?: boolean }) {
  return (
    <span className="relative block min-w-0">
      <select aria-label={label} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)}
        className={`${SELECT} disabled:opacity-60`}>
        {options.map(([v, text]) => <option key={v} value={v} className="bg-window text-text">{text}</option>)}
      </select>
      <ChevronDown size={14} className="pointer-events-none absolute top-2.5 right-2.5 text-dim" />
    </span>
  )
}

function Labeled({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <span className="text-xs text-dim">{label}</span>{children}
    </div>
  )
}

/** "182,400 of 300,000 SU left", or what was used where there is no limit; '' where nothing is known. */
function suText(s: SuLeft): string {
  if (s.cap) return t('terminals.chat.runClusters.suLeft', { left: n(s.left), cap: n(s.cap) })
  if (s.period) return t('terminals.chat.runClusters.suUsed', { used: n(s.used), period: s.period })
  return s.used ? t('terminals.chat.runClusters.suUsedAll', { used: n(s.used) }) : ''
}

const ICON = 'grid size-8 shrink-0 place-items-center rounded-md text-dim hover:bg-hover active:bg-pressed disabled:opacity-30 disabled:hover:bg-transparent'

export function ClusterRow({ r, boss, first, last, su, cap, onCap, cluster, session, onChange, onMove, onBrowse }: {
  r: PickRow; boss: boolean; first: boolean; last: boolean; su?: Record<string, SuLeft>; cap: string
  onCap: (text: string) => void; cluster?: Cluster; session?: Session
  onChange: (fn: (r: PickRow) => PickRow) => void; onMove: (by: -1 | 1) => void; onBrowse: () => void }) {
  const account = accountOf(r)
  const qos = qosChoices(r)
  const left = su?.[r.account]
  const [cores, memory] = biggest(r)
  const size = r.connected && [cores && t('terminals.chat.runClusters.cores', { n: cores }),
    memory && t('terminals.chat.runClusters.memory', { n: n(memory) })].filter(Boolean).join(', ')
  const on = r.use || r.here
  const capBad = parseCap(cap) === 'bad'
  const stays = r.here ? t('terminals.chat.runClusters.here') : boss ? t('terminals.chat.runClusters.agentStays') : undefined
  return (
    <li className={`rounded-xl border px-3 py-2.5 ${on ? 'border-line-strong' : 'border-line opacity-80'}`}>
      <div className="flex min-h-8 items-center gap-2">
        <input type="checkbox" checked={on} disabled={!!stays || (!on && !r.connected)} className="size-4 shrink-0 accent-[var(--color-accent)]"
          aria-label={t('terminals.chat.runClusters.use', { name: r.name })}
          title={stays}
          onChange={(e) => onChange((x) => ({ ...x, use: e.target.checked }))} />
        <span className="grid size-6 shrink-0 place-items-center rounded-full bg-hover text-xs font-semibold tabular-nums">{r.rank}</span>
        <b className="min-w-0 truncate font-semibold">{r.name}</b>
        {size && <span className="min-w-0 truncate text-sm text-dim">{t('terminals.chat.runClusters.biggest', { size })}</span>}
        <span className="flex-1" />
        {boss && <Pill kind="info">{t('terminals.chat.runClusters.agentHere')}</Pill>}
        <button type="button" className={ICON} disabled={first} onClick={() => onMove(-1)}
          aria-label={t('terminals.chat.runClusters.up', { name: r.name })} title={t('terminals.chat.runClusters.up', { name: r.name })}>
          <ChevronUp size={16} /></button>
        <button type="button" className={ICON} disabled={last} onClick={() => onMove(1)}
          aria-label={t('terminals.chat.runClusters.down', { name: r.name })} title={t('terminals.chat.runClusters.down', { name: r.name })}>
          <ChevronDown size={16} /></button>
      </div>
      {!r.connected && <div className="pt-1">
        <p className="pb-2 text-sm text-dim">{t('terminals.chat.runClusters.connect')}</p>
        {cluster && <NotConnected compact cluster={cluster} session={session} what="" />}
      </div>}
      {r.connected && <div className="grid grid-cols-2 gap-x-3 gap-y-2 pt-2 sm:grid-cols-[minmax(0,1.6fr)_minmax(0,1.3fr)_minmax(0,1fr)_minmax(0,1fr)_minmax(0,.95fr)_auto]">
        <Labeled label={t('terminals.chat.runClusters.folder')}>
          <span className="flex min-w-0 gap-1.5">
            <input value={r.folder} readOnly={r.here} spellCheck={false} aria-label={t('terminals.chat.runClusters.folder')}
              title={r.here ? t('terminals.chat.runClusters.here') : r.folder}
              onChange={(e) => onChange((x) => ({ ...x, folder: e.target.value }))}
              className={`h-9 min-w-0 font-mono text-sm ${BOX} ${r.here ? 'text-dim' : ''}`} />
            {!r.here && r.connected && <button type="button" onClick={onBrowse} aria-label={t('app.projects.chooseFolder')}
              title={t('app.projects.chooseFolder')} className="grid size-9 shrink-0 place-items-center rounded-lg border
                border-line-strong hover:bg-hover active:bg-pressed"><FolderOpen size={16} className="text-dim" /></button>}
          </span>
        </Labeled>
        {r.known ? <><Labeled label={t('terminals.chat.runClusters.account')}>
          {r.accounts.length > 1
            ? <Select label={t('terminals.chat.runClusters.account')} value={r.account}
                options={r.accounts.map((a) => [a.name, a.ended ? t('terminals.chat.runClusters.ended', { name: a.name, term: a.ended }) : a.name] as const)}
                onChange={(v) => onChange((x) => withAccount(x, v))} />
            : <span className="flex h-9 items-center truncate text-sm">{r.account}</span>}
          {left && suText(left) && <span className="text-xs text-dim tabular-nums">{suText(left)}</span>}
          {account?.ended && <span className="text-xs text-warn-dot">{t('terminals.chat.runClusters.endedNote', { term: account.ended })}</span>}
        </Labeled>
        <Labeled label={t('terminals.chat.runClusters.queue')}>
          <Select label={t('terminals.chat.runClusters.queue')} value={r.partition}
            options={r.queues.map((q) => [q.name, q.name] as const)} onChange={(v) => onChange((x) => withQueue(x, v))} />
        </Labeled>
        <Labeled label={t('terminals.chat.runClusters.qos')}>
          {qos.length > 1
            ? <Select label={t('terminals.chat.runClusters.qos')} value={r.qos}
                options={qos.map((q) => [q, r.free_qos.includes(q) ? t('terminals.chat.runClusters.free', { qos: q }) : q] as const)}
                onChange={(v) => onChange((x) => ({ ...x, qos: v }))} />
            : <span className="flex h-9 items-center truncate text-sm">{r.qos}</span>}
        </Labeled></> : null}
        <Labeled label={t('terminals.chat.runClusters.suCap')}>
          <input value={cap} inputMode="numeric" spellCheck={false} aria-invalid={capBad}
            aria-label={`${t('terminals.chat.runClusters.suCap')}, ${r.name}`}
            placeholder={t('terminals.chat.runClusters.noCap')} title={t('terminals.chat.runClusters.capTip', { cluster: r.name })}
            onChange={(e) => onCap(e.target.value)}
            className={`h-9 min-w-0 text-sm tabular-nums ${BOX} aria-invalid:border-bad`} />
          {capBad && on && <span className="text-xs text-bad">{t('terminals.chat.runClusters.capBad', { cluster: r.name })}</span>}
        </Labeled>
        <Labeled label={t('terminals.chat.runClusters.jobsHere')}>
          <span className="flex h-9 items-center" title={t('terminals.chat.runClusters.jobsHereTip', { cluster: r.name })}>
            <input type="checkbox" checked={r.jobs} className="size-4 accent-[var(--color-accent)]"
              aria-label={t('terminals.chat.runClusters.jobsHereOf', { name: r.name })}
              onChange={(e) => onChange((x) => ({ ...x, jobs: e.target.checked }))} /></span>
        </Labeled>
      </div>}
      {r.connected && on && !r.jobs && <p className="pt-1.5 text-xs text-dim">{t('terminals.chat.runClusters.jobsOff', { cluster: r.name })}</p>}
    </li>
  )
}
