// The Tools sheet's dialogs: signing in to GitHub with a token, Git's name and email, and uninstalling
// an agent. Each says what it does before it does it.
import { Check, ExternalLink, Trash2 } from 'lucide-react'
import { useEffect, useState, type ReactNode } from 'react'

import { t, tx } from '../../i18n'
import { call } from '../../rpc'
import type { AgentTool, GitSuggest, Removed, Research } from '../../types/research'
import { openLink } from '../app/openLink'
import { EButton } from '../e/EButton'
import { EDialog } from '../e/EDialog'
import { Field } from '../e/Field'
import { BOX } from '../e/styles'
import { noted } from '../report/recent'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import { GoesStays, type Item } from './parts'
import { looksLikeToken, NEW_TOKEN_URL } from './words'

const Lead = ({ children }: { children: ReactNode }) => <p className="mb-3 text-md">{children}</p>
const Fine = ({ children }: { children: ReactNode }) => <p className="mt-3 text-sm text-dim">{children}</p>
const Mono = ({ children }: { children: ReactNode }) => <span className="font-mono text-[13px]">{children}</span>
const errorOf = (e: unknown) => (e instanceof Error ? e.message : String(e))
const yourChats = (n: number) => (n ? t('terminals.research.yourChatsAll', { n }) : t('terminals.research.yourChats'))

function Steps({ steps, busy = false }: { steps: ReactNode[]; busy?: boolean }) {
  return (
    <ol className="flex flex-col gap-2.5">
      {steps.map((s, i) => (
        <li key={i} className="flex items-start gap-2.5">
          <span className="grid size-5 shrink-0 place-items-center rounded-full bg-inset text-xs font-bold">
            {busy ? <Spinner size={12} /> : i + 1}</span>
          <span>{s}</span>
        </li>
      ))}
    </ol>
  )
}

/** One of two choices in a radiogroup: a card with a round mark. */
function Choice({ on, title, text, onPick, onArrow, tag }:
  { on: boolean; title: string; text: string; onPick: () => void; onArrow: () => void; tag?: string }) {
  return (
    <button type="button" role="radio" aria-checked={on} onClick={onPick}
      onKeyDown={(e) => { if (e.key.startsWith('Arrow')) { e.preventDefault(); onArrow() } }}
      tabIndex={on ? 0 : -1}
      className={`mb-2 flex w-full gap-3 rounded-lg px-3.5 py-3 text-left ${on
        ? 'ring-2 ring-text ring-inset' : 'ring-1 ring-line-strong ring-inset hover:bg-hover'}`}>
      <span aria-hidden className={`mt-0.5 size-[18px] shrink-0 rounded-full ${on
        ? 'shadow-[inset_0_0_0_5px_var(--color-text)]' : 'shadow-[inset_0_0_0_2px_var(--color-line-strong)]'}`} />
      <span><span className="block font-semibold">{title}{tag && <span className="ml-2 rounded-md bg-accent/15 px-1.5 py-px align-[1px] text-xs font-semibold text-accent">{tag}</span>}</span>
        <span className="block text-sm text-dim">{text}</span></span>
    </button>
  )
}

/** A token you made on github.com: it goes straight to gh on the cluster (tools.gh_token); HPC Hub keeps no copy. */
export function GhTokenDialog({ data, onClose, onDone }:
  { data: Research; onClose: () => void; onDone: (user: string) => void }) {
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const ok = looksLikeToken(token)
  async function go() {
    setBusy(true)
    setError('')
    try {
      const r = await call<{ user: string }>('tools.gh_token', { cluster: data.cluster, token: token.trim() })
      setToken('')
      onDone(r.user)
    } catch (e) {
      setError(errorOf(e))
      setBusy(false)
    }
  }
  const pick = (what: string, value: string) => (
    <div className="flex justify-between gap-3 text-sm"><span className="text-dim">{what}</span><span>{value}</span></div>
  )
  return (
    <EDialog title={t('terminals.research.token.title')} width={460} onClose={onClose} actions={<>
      <EButton className="flex-1" onClick={onClose}>{t('common.cancel')}</EButton>
      <EButton kind="primary" className="flex-1" disabled={!ok || busy} onClick={go}>
        {busy ? t('terminals.research.token.signingIn') : t('terminals.research.sheet.signIn')}</EButton>
    </>}>
      <div className="px-5">
        <Steps steps={[
          <div key="make" className="w-full">
            <p className="mb-2 font-semibold">{t('terminals.research.token.make')}</p>
            <EButton className="w-full" icon={ExternalLink} onClick={() => openLink(NEW_TOKEN_URL)}>
              {t('terminals.research.token.openNew')}</EButton>
            <div className="mt-2.5 flex flex-col gap-1 rounded-lg bg-inset px-3 py-2.5">
              {pick(t('terminals.research.token.repoAccess'), t('terminals.research.token.repoAccessPick'))}
              {pick(t('terminals.research.token.contents'), t('terminals.research.token.readWrite'))}
              {pick(t('terminals.research.token.pullsIssues'), t('terminals.research.token.readWriteIf'))}
              {pick(t('terminals.research.token.expires'), t('terminals.research.token.yourChoice'))}
            </div>
            <p className="mt-1.5 text-sm text-dim">{t('terminals.research.token.pickNote')}</p>
          </div>,
          <div key="paste" className="w-full">
            <Field label={t('terminals.research.token.paste')} type="password" placeholder="github_pat_..." value={token} autoFocus
              onChange={(e) => { setToken(e.target.value); setError('') }}
              onKeyDown={(e) => { if (e.key === 'Enter' && ok && !busy) go() }} />
            <p className="text-sm text-dim">{tx('terminals.research.token.kept', { cluster: data.name, path: <Mono>~/.config/gh</Mono> })}</p>
          </div>,
        ]} />
        {error && <p role="alert" className="mt-3 text-bad">{error}</p>}
      </div>
    </EDialog>
  )
}

/** Git's name and email on the cluster; from GitHub (your name and its private address) when gh is signed in. */
export function GitDialog({ data, after, onClose, onDone }:
  { data: Research; after: boolean; onClose: () => void; onDone: () => void }) {
  const toast = useToast()
  const [name, setName] = useState(data.git.name)
  const [email, setEmail] = useState(data.git.email)
  const [fromGh, setFromGh] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const signedIn = after || data.gh.signed_in
  useEffect(() => {
    if (!signedIn) return
    call<GitSuggest>('tools.git_suggest', { cluster: data.cluster }).then((s) => {
      if (!s.login) return
      setName((n) => n || s.name)
      setEmail((m) => { if (!m) setFromGh(true); return m || s.email })
    }).catch(noted('Could not read the git name and email'))
  }, [signedIn, data.cluster])
  async function save() {
    setBusy(true)
    setError('')
    try {
      await call('tools.git_identity', { cluster: data.cluster, name, email })
      toast(t('terminals.research.git.saved', { cluster: data.name }))
      onDone()
    } catch (e) {
      setError(errorOf(e))
      setBusy(false)
    }
  }
  return (
    <EDialog title={after ? t('terminals.research.git.signedIn') : t('terminals.research.gitName')} width={460} onClose={onClose}
      actions={<>
        <EButton className="flex-1" onClick={onClose}>{after ? t('terminals.research.git.later') : t('common.cancel')}</EButton>
        <EButton kind="primary" className="flex-1" disabled={busy || !name.trim() || !email.trim()} onClick={save}>
          {t('common.save')}</EButton>
      </>}>
      <div className="px-5">
        {after && <p className="mb-4 flex items-center gap-2.5 font-semibold">
          <span className="grid size-6 place-items-center rounded-full bg-ok-dot text-white"><Check size={14} /></span>
          {t('terminals.research.git.signedInOn', { cluster: data.name })}</p>}
        <Lead>{after ? t('terminals.research.git.now') : t('terminals.research.git.everyCommit', { cluster: data.name })}</Lead>
        <label className="mb-3.5 flex flex-col gap-1.5">
          <span className="font-semibold">{t('terminals.research.git.name')}</span>
          <input className={`${BOX} h-10`} value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="mb-1 flex flex-col gap-1.5">
          <span className="font-semibold">{t('terminals.research.git.email')}</span>
          <input className={`${BOX} h-10`} value={email} onChange={(e) => { setEmail(e.target.value); setFromGh(false) }} />
          {fromGh && <span className="text-sm text-dim">{t('terminals.research.git.private')}</span>}
        </label>
        {error && <p role="alert" className="mt-2 text-sm text-bad">{error}</p>}
      </div>
    </EDialog>
  )
}

/** Uninstall an agent: the program, or the program and its sign-in. Never its chats. */
export function UninstallDialog({ data, agent, onClose, onDone }:
  { data: Research; agent: AgentTool; onClose: () => void; onDone: (text: string) => void }) {
  const toast = useToast()
  const [signin, setSignin] = useState(false)
  const [busy, setBusy] = useState(false)
  const L = agent.layout
  const signIn: Item = [t('terminals.research.agentSignIn', { name: agent.name }), L.signin]
  const goes: Item[] = [[t('terminals.research.program'), L.program], ...(signin ? [signIn] : [])]
  const stays: Item[] = [[yourChats(agent.chats), [L.chats], true], ...(signin ? [] : [signIn]), [t('terminals.research.settings'), [L.stays]]]
  async function go() {
    setBusy(true)
    try {
      const r = await call<Removed>('tools.agent_uninstall', { cluster: data.cluster, agent: agent.id, signin })
      const done = t(signin ? 'terminals.research.uninstall.doneSignedOut' : 'terminals.research.uninstall.done', { name: agent.name, cluster: data.name })
      onDone(r.kept.length ? `${done} ${t('terminals.research.uninstall.kept', { paths: r.kept.join(', '), name: agent.name })}` : done)
    } catch (e) {
      toast(errorOf(e), { kind: 'error' })
      setBusy(false)
    }
  }
  const choice = (value: boolean, title: string, text: string) => (
    <Choice key={String(value)} on={signin === value} title={title} text={text} onPick={() => setSignin(value)}
      onArrow={() => setSignin(!signin)} />
  )
  return (
    <EDialog title={t('terminals.research.uninstall.title', { name: agent.name, cluster: data.name })} width={560} onClose={onClose} actions={<>
      <EButton className="flex-1" autoFocus onClick={onClose}>{t('terminals.research.uninstall.keep', { name: agent.name })}</EButton>
      <EButton kind="danger" className="flex-1" disabled={busy} onClick={go}>{busy ? t('terminals.research.uninstall.uninstalling') : t('terminals.research.uninstall.uninstall')}</EButton>
    </>}>
      <div className="px-5">
        <div role="radiogroup" aria-label={t('terminals.research.uninstall.what')}>
          {choice(false, t('terminals.research.uninstall.programOnly'), t('terminals.research.uninstall.programOnlyText'))}
          {choice(true, t('terminals.research.uninstall.andSignIn'), t('terminals.research.uninstall.andSignInText', { name: agent.name, cluster: data.name }))}
        </div>
        <div className="mt-3"><GoesStays goes={goes} stays={stays} goesIcon={Trash2} /></div>
        <Fine>{t('terminals.research.uninstall.fine', { name: agent.name })}</Fine>
      </div>
    </EDialog>
  )
}
