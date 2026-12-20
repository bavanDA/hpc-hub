// Git for a paper, from the three dots: Get the latest, Push and Compare run in the History view, which pulls first;
// Commit, history and remote is the repository's details. before() saves the open file first.
import { ArrowDown, ArrowUp, Copy, GitCommitHorizontal, History } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { lastLine, type Where } from '@shared/components/latex/git/where'
import { copyText } from '@shared/components/terminals/xterm'
import { Spinner } from '@shared/components/ui/Spinner'
import { t, tn, type TextKey } from '@shared/i18n'
import { call } from '@shared/rpc'
import type { Commit, GitInfo } from '@shared/types/latex'
import { Button, Dialog, Field, MainButton, Row, Section, useToast } from '../../ui'

const DONE: Record<'commit' | 'pull' | 'push', TextKey> = { commit: 'phone.papers.git.committed',
  pull: 'phone.papers.git.pulled', push: 'phone.papers.git.pushed' }
export type SafeGit = { push: () => void; pull: () => void; timeline: () => void }

export function GitDialog({ where, before, onPulled, safe, onClose }: { where: Where; before: () => Promise<boolean>
  onPulled: () => void; safe: SafeGit; onClose: () => void }) {
  const [details, setDetails] = useState(false)
  if (details) return <RepoDialog where={where} before={before} onPulled={onPulled} onClose={onClose} />
  const go = (fn: () => void) => () => { onClose(); fn() }
  return (
    <Dialog title={t('phone.papers.git.title')} width={420} onClose={onClose}>
      <div className="border-t border-line">
        <Row icon={ArrowDown} label={t('phone.papers.git.getLatest')} sub={t('phone.papers.git.fromRemote')}
          onPress={go(safe.pull)} />
        <Row icon={ArrowUp} label={t('phone.papers.git.push')} sub={t('phone.papers.git.pullsFirst')} onPress={go(safe.push)} />
        <Row icon={History} label={t('phone.papers.git.timeline')} sub={t('phone.papers.git.compareAny')}
          onPress={go(safe.timeline)} />
        <Row icon={GitCommitHorizontal} label={t('phone.papers.git.details')} opens onPress={() => setDetails(true)} />
      </div>
    </Dialog>
  )
}

function RepoDialog({ where, before, onPulled, onClose }:
  { where: Where; before: () => Promise<boolean>; onPulled: () => void; onClose: () => void }) {
  const toast = useToast()
  const [info, setInfo] = useState<GitInfo | null>(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState('')
  const [shown, setShown] = useState<Commit | null>(null)
  const load = useCallback(() => {
    call<GitInfo>('latex.git_info', where).then((i) => { setInfo(i); setError('') })
      .catch((e: Error) => setError(e.message))
  }, [where])
  useEffect(load, [load])

  const run = async (what: 'commit' | 'pull' | 'push') => {
    if (busy || !(await before())) return
    setBusy(what)
    try {
      await call(`latex.git_${what}`, what === 'commit' ? { ...where, message } : where)
      toast(t(DONE[what]))
      if (what === 'commit') setMessage('')
      if (what === 'pull') onPulled()
      load()
    } catch (e) {
      toast(t('phone.papers.git.failed', { error: lastLine((e as Error).message) }))
    } finally { setBusy('') }
  }

  return (
    <Dialog title={t('phone.papers.git.title')} width={520} onClose={onClose}>
      {error ? <p className="px-5 py-8 text-center text-bad">{error}</p>
        : !info ? <div className="grid h-40 place-items-center"><Spinner size={24} /></div>
        : !info.root ? <p className="px-5 py-8 text-center text-dim">
            {t('phone.papers.git.notRepo', { folder: where.folder })}</p>
        : <>
          <div className="border-t border-line">
            <Row label={t('phone.papers.git.branch')} value={info.branch || t('phone.papers.git.detached')} />
            {info.remotes.length ? info.remotes.map((r) => (
              <Row key={r.name} label={r.name === 'origin' ? t('phone.papers.git.remote')
                : t('phone.papers.git.remoteNamed', { name: r.name })}
                sub={<span className="[overflow-wrap:anywhere]">{r.url}</span>}>
                <button aria-label={t('phone.papers.git.copyAddress')} onClick={() => copyText(r.url)
                  .then((ok) => toast(ok ? t('common.copied') : t('common.couldNotCopy')))}
                  className="grid size-9 shrink-0 place-items-center rounded-md text-dim active:bg-pressed"><Copy size={16} /></button>
              </Row>
            )) : <Row label={t('phone.papers.git.remote')} value={t('phone.papers.git.none')} />}
          </div>
          <div className="flex gap-2 px-5 pt-3">
            <Button className="flex-1" disabled={!!busy} onClick={() => run('pull')}>
              {busy === 'pull' ? <Spinner size={16} /> : <ArrowDown size={16} />} {t('phone.papers.git.pull')}</Button>
            <Button className="flex-1" disabled={!!busy || !info.remotes.length} onClick={() => run('push')}>
              {busy === 'push' ? <Spinner size={16} /> : <ArrowUp size={16} />} {t('phone.papers.git.push')}</Button>
          </div>

          <Section title={info.changes.length ? tn('phone.papers.git.changed', info.changes.length)
            : t('phone.papers.git.nothingToCommit')}>
            {info.changes.slice(0, 40).map((c) => (
              <div key={c.path} className="flex min-h-11 items-center gap-3 border-b border-line px-5 py-2">
                <span className="w-9 shrink-0 font-mono text-sm font-semibold text-dim">
                  {c.status === '??' ? t('phone.papers.git.new') : c.status}</span>
                <span className="min-w-0 flex-1 font-mono text-sm break-all">
                  {c.old_path ? `${c.old_path} → ${c.path}` : c.path}</span>
              </div>
            ))}
          </Section>
          {info.changes.length > 0 && (
            <form className="px-5 pt-1" onSubmit={(e) => { e.preventDefault(); if (message.trim()) void run('commit') }}>
              <Field label={t('phone.papers.git.message')} value={message} placeholder={t('phone.papers.git.messagePlaceholder')}
                onChange={(e) => setMessage(e.target.value)} />
              <MainButton icon={busy === 'commit' ? undefined : GitCommitHorizontal} disabled={!message.trim() || !!busy}
                onClick={() => void run('commit')}>{busy === 'commit' && <Spinner size={16} />} {t('phone.papers.git.commit')}</MainButton>
              <p className="mt-1.5 text-xs text-dim">{t('phone.papers.git.commitTakes')}</p>
            </form>
          )}

          <Section title={t('phone.papers.git.history', { n: info.history.length })}>
            {info.history.map((c) => (
              <Row key={c.hash} label={c.subject} sub={`${c.hash} · ${c.date} · ${c.author}`} opens
                onPress={() => setShown(c)} />
            ))}
            {!info.history.length && <p className="border-b border-line px-5 py-3 text-dim">{t('phone.papers.git.noCommits')}</p>}
          </Section>
        </>}
      {shown && <CommitShown where={where} commit={shown} onClose={() => setShown(null)} />}
    </Dialog>
  )
}

function CommitShown({ where, commit, onClose }: { where: Where; commit: Commit; onClose: () => void }) {
  const [text, setText] = useState<string | null>(null)
  useEffect(() => {
    call<string>('latex.git_show', { ...where, commit: commit.hash }).then(setText).catch((e: Error) => setText(e.message))
  }, [where, commit.hash])
  return (
    <Dialog title={commit.subject} onClose={onClose}>
      <p className="px-5 pb-2 text-sm text-dim">{commit.hash} · {commit.date} · {commit.author}</p>
      {text === null ? <div className="grid h-40 place-items-center"><Spinner size={24} /></div>
        : <pre className="mx-5 mb-2 overflow-x-auto rounded-lg bg-soft p-3 font-mono text-xs leading-[18px] select-text">
            {text.split('\n').map((l, i) => (
              <div key={i} className={l.startsWith('+') && !l.startsWith('+++') ? 'font-semibold'
                : l.startsWith('-') && !l.startsWith('---') ? 'text-dim' : l.startsWith('@@') ? 'text-dim' : ''}>{l || ' '}</div>))}</pre>}
    </Dialog>
  )
}
