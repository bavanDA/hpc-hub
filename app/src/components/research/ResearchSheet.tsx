// The cluster card's Tools: what this cluster has for research, each with what you can do about it. It looks when
// it opens (one quick read-only call on the login node), not on every page load; Check again looks once more.
import { ArrowLeftRight, GitCommitHorizontal, KeyRound, Layers, LogOut, MoreVertical, Package, RefreshCw, Sigma, Trash2, type LucideIcon } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import { t, tn } from '../../i18n'
import { useGo } from '../../nav'
import { call } from '../../rpc'
import type { GlobusStatus } from '../../types/globus'
import type { AgentTool, Research } from '../../types/research'
import { agentIcon } from '../agents/AgentIcon'
import { EButton } from '../e/EButton'
import { EDialog } from '../e/EDialog'
import { Menu, type MenuItem } from '../projects/Menu'
import { markOld, restartOld } from '../terminals/updated'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import { GhTokenDialog, GitDialog, UninstallDialog } from './dialogs'
import { GithubIcon, Group, ToolRow } from './parts'
import { WorkPanel } from './WorkPanel'
import { askWork, startWork, useWork, type WorkKind } from './work'
import { agentLine, checkedWords, condaLine, ghLine, gitLine, globusLine, leanLine, updateTo, uvLine, workLine, type Line } from './words'

type Open = null | 'token' | { git: boolean } | { uninstall: AgentTool }

const errorOf = (e: unknown) => (e instanceof Error ? e.message : String(e))

export function ResearchSheet({ cluster, name, onClose }: { cluster: string; name: string; onClose: () => void }) {
  const toast = useToast()
  const go = useGo()
  const [data, setData] = useState<Research | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [open, setOpen] = useState<Open>(null)
  const close = useCallback(() => setOpen(null), [])

  const look = useCallback(() => {
    call<Research>('tools.research', { cluster })
      .then((d) => { setData(d); setError('') })
      .catch((e) => setError(errorOf(e)))
      .finally(() => setBusy(false))
  }, [cluster])
  useEffect(look, [look])  // busy from the start
  // Globus: what HPC Hub already knows (no call to the cluster); a failure only leaves its row out
  const [globus, setGlobus] = useState<GlobusStatus | null>(null)
  const lookGlobus = useCallback(() => {
    call<GlobusStatus>('globus.status').then(setGlobus).catch(() => setGlobus(null))  // quiet: the row stays out
  }, [])
  useEffect(lookGlobus, [lookGlobus])
  const load = useCallback(() => { setBusy(true); look(); lookGlobus() }, [look, lookGlobus])

  const done = useCallback((text: string) => { setOpen(null); toast(text); load() }, [toast, load])

  const btn = (label: string, onClick: () => void, quiet = false) =>
    <EButton small kind={quiet ? 'quiet' : 'plain'} onClick={onClick}>{label}</EButton>
  const more = (label: string, items: MenuItem[]) => items.length > 0 && (
    <Menu groups={[items]} label={label} trigger={<MoreVertical size={20} />}
      className="grid size-9 shrink-0 place-items-center rounded-full text-dim hover:bg-hover" />)

  const row = { cluster, place: name, onEnd: load }
  function agentRow(a: AgentTool) {
    return (
      <WorkRow key={a.id} {...row} tool={a.id} icon={agentIcon(a.id)} name={a.name} line={agentLine(a)}
        installed={a.installed} signIn={a.installed && !a.signed_in} update={a.update}
        menu={(work) => more(t('terminals.research.sheet.moreFor', { name: a.name }), [
          ...(a.signed_in && a.can_sign_out ? [{ label: t('terminals.research.sheet.signOutOf', { name: a.name }), icon: LogOut,
            onClick: () => work('signout') }] : []),
          ...(a.can_uninstall ? [{ label: t('terminals.research.sheet.uninstall', { name: a.name }), icon: Trash2, danger: true,
            onClick: () => setOpen({ uninstall: a }) }] : []),
        ])} />
    )
  }

  const d = data && { ...data, name }  // the card's name for it
  return (
    <>
      <EDialog title={t('terminals.research.sheet.title', { name })} width={560} onClose={onClose}>
        <div className="flex items-center gap-1.5 px-4 pb-2 text-sm text-dim sm:px-5" role="status">
          {busy ? <><Spinner />{t('terminals.research.sheet.checking', { name })}</>
            : d ? checkedWords(d.checked) : ''}
          {!busy && <EButton small kind="quiet" icon={RefreshCw} className="ml-auto" onClick={load}>{t('terminals.research.sheet.checkAgain')}</EButton>}
        </div>
        {error && !busy && <p role="alert" className="px-5 pb-3 text-bad">{t('terminals.research.sheet.couldNotCheck', { name, error })}</p>}
        {!d && busy && <Skeleton />}
        {d && (
          <div className={busy ? 'opacity-60' : ''}>
            <Group title="GitHub">
              <WorkRow {...row} tool="gh" icon={GithubIcon} name="GitHub CLI (gh)" line={ghLine(d.gh)}
                installed={d.gh.installed} signIn={d.gh.installed && !d.gh.signed_in} update={d.gh.update}
                menu={(work) => d.gh.installed && more(t('terminals.research.sheet.moreFor', { name: 'GitHub CLI' }), !d.gh.signed_in
                  ? [{ label: t('terminals.research.work.withToken'), icon: KeyRound, onClick: () => setOpen('token') }]
                  : [{ label: t('terminals.research.sheet.signOutOf', { name: 'GitHub' }), icon: LogOut, onClick: () => work('signout') }])} />
              <ToolRow icon={GitCommitHorizontal} name={t('terminals.research.gitName')} line={gitLine(d.git)}>
                {d.git.installed && (d.git.name && d.git.email ? btn(t('terminals.research.sheet.change'), () => setOpen({ git: false }), true)
                  : btn(d.gh.signed_in ? t('terminals.research.sheet.setFromGitHub') : t('terminals.research.sheet.set'), () => setOpen({ git: false })))}
              </ToolRow>
            </Group>
            <Group title={t('terminals.research.sheet.languages')}>
              <WorkRow {...row} tool="lean" icon={Sigma} name="Lean" line={leanLine(d.lean)} installed={d.lean.installed} />
              <WorkRow {...row} tool="uv" icon={Package} name="uv" line={uvLine(d.uv)} installed={d.uv.installed}
                update={d.uv.update} />
              <ToolRow icon={Layers} name="Conda" line={condaLine(d.conda)} />
            </Group>
            <Group title={t('terminals.research.sheet.aiAgents')}>{d.agents.map(agentRow)}</Group>
            {globus && <GlobusGroup status={globus} cluster={cluster}
              onGo={() => { onClose(); go('globus', { cluster }) }} />}
            <p className="px-4 pt-3 pb-2 text-sm text-dim sm:px-5">
              {t('terminals.research.sheet.inHome')}</p>
          </div>
        )}
      </EDialog>
      {d && open === 'token' && <GhTokenDialog data={d} onClose={close} onDone={() => { setOpen({ git: true }); load() }} />}
      {d && open && typeof open === 'object' && 'git' in open && <GitDialog data={d} after={open.git} onClose={close}
        onDone={() => { setOpen(null); load() }} />}
      {d && open && typeof open === 'object' && 'uninstall' in open && <UninstallDialog data={d} agent={open.uninstall}
        onClose={close} onDone={done} />}
    </>
  )
}

/** A tool that can be installed, updated, signed in to or out of, all in its row. */
function WorkRow({ cluster, place, tool, icon, name, line, installed, signIn = false, update = '', menu, onEnd }: {
  cluster: string; place: string; tool: string; icon: LucideIcon; name: string; line: Line; installed: boolean
  signIn?: boolean; update?: string; menu?: (work: (kind: WorkKind) => void) => ReactNode; onEnd: () => void
}) {
  const toast = useToast()
  const work = useWork(cluster, tool)
  const ended = (kind: WorkKind) => {
    if (kind !== 'update' || !AGENT_IDS.has(tool)) return void toast(t(DONE[kind], { name }))
    // its running chats keep the old version until they restart
    markOld(cluster, tool, name, update).then((keys) => {
      if (!keys.length) return toast(t(DONE.update, { name }))
      toast(tn('terminals.updated.toast', keys.length, { who: name }), { stay: true, action: { label: tn('terminals.updated.restartAll', keys.length),
        run: () => void restartOld(keys).then((n) => {
          const left = keys.length - n
          toast([n > 0 && tn('terminals.updated.done', n), left > 0 && tn('terminals.updated.left', left)].filter(Boolean).join('. '))
        }) } })
    }).catch(() => toast(t(DONE.update, { name })))  // the list couldn't be read: the update itself went well
  }
  // looks again when it ends, also when this window was opened after it began
  const was = useRef(work)
  useEffect(() => { if (was.current && !work) onEnd(); was.current = work }, [work, onEnd])
  const here = useRef(true)
  useEffect(() => { here.current = true; return () => { here.current = false } }, [])
  // with this window closed, no row says it
  const failed = (why: string) => { if (!here.current) toast(`${name}: ${why}`, { kind: 'error' }) }
  const start = (kind: WorkKind) => (kind === 'signout' ? askWork(cluster, tool, kind) : startWork(cluster, tool, kind, ended, undefined, failed))
  const button = (label: string, kind: WorkKind) => <EButton small onClick={() => start(kind)}>{label}</EButton>
  return (
    <ToolRow icon={icon} name={name} line={work ? workLine(work) : line}
      below={work && <WorkPanel cluster={cluster} tool={tool} name={name} place={place} work={work} onAgain={start} onEnd={ended} onFail={failed} />}>
      {!work && <>
        {!installed && button(t('terminals.research.sheet.install'), 'install')}
        {signIn && button(t('terminals.research.sheet.signIn'), 'signin')}
        {update && button(updateTo(update), 'update')}
        {menu?.(start)}
      </>}
    </ToolRow>
  )
}
const AGENT_IDS = new Set(['claude', 'codex', 'agy', 'cursor'])
const DONE = { install: 'terminals.research.work.doneInstall', update: 'terminals.research.work.doneUpdate',
  signin: 'terminals.research.work.doneSignin', signout: 'terminals.research.work.doneSignout' } as const

function Skeleton() {
  const row = (w: number) => (
    <li className="flex min-h-[60px] items-center gap-3 border-b border-line py-2.5 pr-3 pl-5">
      <span className="size-9 shrink-0 rounded-lg bg-inset" />
      <span className="flex flex-1 flex-col gap-2">
        <span className="h-3 animate-pulse rounded bg-inset" style={{ width: `${w}%` }} />
        <span className="h-3 animate-pulse rounded bg-inset" style={{ width: `${w + 20}%` }} />
      </span>
    </li>
  )
  return (
    <div aria-hidden>
      <Group title="GitHub">{row(30)}{row(40)}</Group>
      <Group title={t('terminals.research.sheet.aiAgents')}>{row(25)}{row(35)}</Group>
    </div>
  )
}

const GLOBUS_BUTTON = { open: 'terminals.research.sheet.openTransfer', signin: 'terminals.research.sheet.signIn',
  pick: 'terminals.research.sheet.pickOne', setup: 'terminals.research.sheet.setUp' } as const

/** At the bottom (the owner, 2026-12-08): whether Globus is set up for this cluster, and its next step. */
function GlobusGroup({ status, cluster, onGo }: { status: GlobusStatus; cluster: string; onGo: () => void }) {
  const { line, step } = globusLine(status, cluster)
  return (
    <Group title={t('terminals.research.sheet.fileTransfer')}>
      <ToolRow icon={ArrowLeftRight} name="Globus" line={line}>
        <EButton small kind="plain" onClick={onGo}>{t(GLOBUS_BUTTON[step])}</EButton>
      </ToolRow>
    </Group>
  )
}
