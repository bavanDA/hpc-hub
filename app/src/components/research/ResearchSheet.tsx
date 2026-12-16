// The cluster card's Tools: what this cluster has for research, each with what you can do about it. It looks when
// it opens (one quick read-only call on the login node), not on every page load; Check again looks once more.
import { ArrowLeftRight, GitCommitHorizontal, Layers, LogOut, MoreVertical, Package, RefreshCw, Sigma, Trash2 } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import { call } from '../../rpc'
import type { GlobusStatus } from '../../types/globus'
import type { AgentTool, Research } from '../../types/research'
import type { Started } from '../../types/tools'
import { agentIcon } from '../agents/AgentIcon'
import { EButton } from '../e/EButton'
import { EDialog } from '../e/EDialog'
import { Menu, type MenuItem } from '../projects/Menu'
import { openTmux } from '../terminals/tabs'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import { GhInstallDialog, GhSignInDialog, GitDialog, SignOutDialog, ToolInstallDialog, UninstallDialog } from './dialogs'
import { GithubIcon, Group, ToolRow } from './parts'
import { agentLine, checkedWords, condaLine, ghLine, gitLine, globusLine, leanLine, updateTo, uvLine } from './words'

type Open = null | 'gh-install' | 'gh-signin' | 'gh-signout' | { git: boolean } | { install: 'lean' | 'uv' }
  | { signout: AgentTool } | { uninstall: AgentTool }

const errorOf = (e: unknown) => (e instanceof Error ? e.message : String(e))

/** onAgent: start the agent (its first start asks you to sign in). */
export function ResearchSheet({ cluster, name, onClose, onAgent }:
  { cluster: string; name: string; onClose: () => void; onAgent: (agent: string) => void }) {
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
  const signedIn = useCallback(() => { setOpen({ git: true }); load() }, [load])

  async function terminal(method: string, params: Record<string, unknown>) {
    try {
      const tab = await call<Started>(method, { cluster, ...params })
      openTmux(cluster, tab)
      onClose()
      go('terminals')
    } catch (e) {
      toast(errorOf(e), { kind: 'error' })
    }
  }

  const btn = (label: string, onClick: () => void, quiet = false) =>
    <EButton small kind={quiet ? 'quiet' : 'plain'} onClick={onClick}>{label}</EButton>
  // a newer version is out (tools.research asked where its installer looks): its own update, in a terminal
  const update = (version: string, method: string, params: Record<string, unknown>) => updateTo(version)
    && btn(updateTo(version), () => terminal(method, params))
  const more = (label: string, items: MenuItem[]) => items.length > 0 && (
    <Menu groups={[items]} label={label} trigger={<MoreVertical size={20} />}
      className="grid size-9 shrink-0 place-items-center rounded-full text-dim hover:bg-hover" />)

  function agentRow(a: AgentTool) {
    const items: MenuItem[] = [
      ...(a.signed_in && a.can_sign_out ? [{ label: t('terminals.research.sheet.signOutOf', { name: a.name }), icon: LogOut,
        onClick: () => setOpen({ signout: a }) }] : []),
      ...(a.can_uninstall ? [{ label: t('terminals.research.sheet.uninstall', { name: a.name }), icon: Trash2, danger: true,
        onClick: () => setOpen({ uninstall: a }) }] : []),
    ]
    return (
      <ToolRow key={a.id} icon={agentIcon(a.id)} name={a.name} line={agentLine(a)}>
        {!a.installed && btn(t('terminals.research.sheet.install'), () => terminal('tools.agent_install', { agent: a.id }))}
        {a.installed && !a.signed_in && btn(t('terminals.research.sheet.signIn'), () => { onClose(); onAgent(a.id) })}
        {update(a.update, 'tools.agent_update', { agent: a.id })}
        {more(t('terminals.research.sheet.moreFor', { name: a.name }), items)}
      </ToolRow>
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
              <ToolRow icon={GithubIcon} name="GitHub CLI (gh)" line={ghLine(d.gh)}>
                {!d.gh.installed && btn(t('terminals.research.sheet.install'), () => setOpen('gh-install'))}
                {d.gh.installed && !d.gh.signed_in && btn(t('terminals.research.sheet.signIn'), () => setOpen('gh-signin'))}
                {update(d.gh.update, 'tools.tool_update', { tool: 'gh' })}
                {d.gh.signed_in && more(t('terminals.research.sheet.moreFor', { name: 'GitHub CLI' }),
                  [{ label: t('terminals.research.sheet.signOutOf', { name: 'GitHub' }), icon: LogOut, onClick: () => setOpen('gh-signout') }])}
              </ToolRow>
              <ToolRow icon={GitCommitHorizontal} name={t('terminals.research.gitName')} line={gitLine(d.git)}>
                {d.git.installed && (d.git.name && d.git.email ? btn(t('terminals.research.sheet.change'), () => setOpen({ git: false }), true)
                  : btn(d.gh.signed_in ? t('terminals.research.sheet.setFromGitHub') : t('terminals.research.sheet.set'), () => setOpen({ git: false })))}
              </ToolRow>
            </Group>
            <Group title={t('terminals.research.sheet.languages')}>
              <ToolRow icon={Sigma} name="Lean" line={leanLine(d.lean)}>
                {!d.lean.installed && btn(t('terminals.research.sheet.install'), () => setOpen({ install: 'lean' }))}
              </ToolRow>
              <ToolRow icon={Package} name="uv" line={uvLine(d.uv)}>
                {!d.uv.installed && btn(t('terminals.research.sheet.install'), () => setOpen({ install: 'uv' }))}
                {update(d.uv.update, 'tools.tool_update', { tool: 'uv' })}
              </ToolRow>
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
      {d && open === 'gh-install' && <GhInstallDialog data={d} onClose={close}
        onDone={() => { setOpen('gh-signin'); load() }} />}
      {d && open === 'gh-signin' && <GhSignInDialog data={d} onClose={close} onDone={signedIn} />}
      {d && open === 'gh-signout' && <SignOutDialog data={d} agent={null} onClose={close} onDone={done} />}
      {d && open && typeof open === 'object' && 'git' in open && <GitDialog data={d} after={open.git} onClose={close}
        onDone={() => { setOpen(null); load() }} />}
      {d && open && typeof open === 'object' && 'install' in open && <ToolInstallDialog data={d} tool={open.install}
        onClose={close} onInstall={() => terminal('tools.tool_install', { tool: open.install })} />}
      {d && open && typeof open === 'object' && 'signout' in open && <SignOutDialog data={d} agent={open.signout}
        onClose={close} onDone={done} />}
      {d && open && typeof open === 'object' && 'uninstall' in open && <UninstallDialog data={d} agent={open.uninstall}
        onClose={close} onDone={done} />}
    </>
  )
}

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
