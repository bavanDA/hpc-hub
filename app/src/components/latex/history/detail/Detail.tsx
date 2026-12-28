import { Circle, History as HistoryIcon, Pencil } from 'lucide-react'
import { type ReactNode, useEffect, useState } from 'react'

import { t } from '../../../../i18n'
import type { About, Changes, GitState, HCommit, Refs, SavedVersion } from '../../../../types/history'
import { Spinner } from '../../../ui/Spinner'
import { useToast } from '../../../useToast'
import { remember, remembered } from '../../storage'
import { AskBox } from '../ask/AskBox'
import { Thread } from '../ask/Thread'
import { DiffView } from '../diff/DiffView'
import type { Asking, Layout, PutBack } from '../diff/types'
import { fileName, lastLine, shortHash, when } from '../format'
import { git, type Where } from '../git'
import type { Go } from '../go'
import type { Sel } from '../list/CommitList'
import { isLine } from '../notes/places'
import type { CardSpot } from '../notes/SpotCard'
import { PdfView } from '../pdf/PdfView'
import { Segments } from '../ui/Segments'
import type { Assist } from '../useAssist'
import { CommitHead } from './CommitHead'
import { CompareHead } from './CompareHead'
import { NowHead } from './NowHead'
import { SavedHead } from './SavedHead'

export type DetailProps = {
  sel: Sel
  where: Where
  state: GitState
  commits: HCommit[]
  saved: SavedVersion[]
  refs: Refs | null
  clusterName: string
  main: string
  pdf: Uint8Array | null
  guard: (what: string, run: () => void) => void
  onOpen: (path: string, line: number) => void
  onFiles: () => void
  onRefresh: () => Promise<void>
  onSel: (s: Sel) => void
  onPickInList: (side: 'from' | 'to') => void
  onCommit: (message: string, push: boolean) => Promise<boolean>
  onCommitSplit: (commits: { message: string; files: string[] }[], push: boolean) => Promise<boolean>
  assist: Assist
  go: Go
  onSpot: (s: CardSpot) => void
  onPin: (id: string) => void
}

type AskOpen = { anchor: string; about: About; title: string }
export function Detail(p: DetailProps) {
  const { sel, where, state, commits, saved } = p
  const toast = useToast()
  const [pane, setPaneState] = useState<'latex' | 'pdf'>(() => remembered('history.pane', 'latex'))
  const [layout, setLayoutState] = useState<Layout>(() => remembered('history.layout', sel.kind === 'now' ? 'inline' : 'split'))
  const [changes, setChanges] = useState<Changes | null>(null)
  const [failed, setFailed] = useState('')
  const [more, setMore] = useState(false)
  const [asking, setAsking] = useState<AskOpen | null>(null)
  const setPane = (v: 'latex' | 'pdf') => { setPaneState(v); remember('history.pane', v) }
  const setLayout = (v: Layout) => { setLayoutState(v); remember('history.layout', v) }
  const commit = sel.kind === 'commit' ? commits.find((c) => c.hash === sel.hash) ?? null : null
  const version = sel.kind === 'saved' ? saved.find((v) => v.hash === sel.hash) ?? null : null
  const [from, to] = sel.kind === 'commit' ? [commit?.parents[0] ?? '', sel.hash]
    : sel.kind === 'compare' ? [sel.from, sel.to] : sel.kind === 'saved' ? [sel.hash, ''] : ['', '']
  const [reloads, setReloads] = useState(0)
  const frm = sel.kind === 'commit' ? '' : from
  const context = more ? 100000 : 3
  useEffect(() => {
    git<Changes>('changes', where, { frm, to, context }).then((c) => { setChanges(c); setFailed('') })
      .catch((e: Error) => setFailed(lastLine(e.message)))
  }, [where, frm, to, context, reloads])
  const load = () => { setFailed(''); setReloads((n) => n + 1) }
  const abs = (path: string) => `${state.root}/${path}`
  const putBack = async (b: PutBack) => {
    try {
      await git('put_back', where, b)
      toast(b.lines.length > 1 ? t('latex.history.detail.linesPutBack') : b.lines.length ? t('latex.history.detail.linePutBack')
        : t('latex.history.detail.removed'))
      p.onFiles()
      load()
    } catch (e) { toast(lastLine((e as Error).message), { kind: 'error' }) }
  }
  const pdfFrom = sel.kind === 'now' ? state.head : from
  // asks: threads under the header ("top") or under a row of the diff, for this selection
  const { assist } = p
  const scope = sel.kind === 'commit' ? `c:${sel.hash}` : sel.kind === 'compare' ? `r:${sel.from}..${sel.to}`
    : sel.kind === 'saved' ? `s:${sel.hash}` : 'now'
  const at = sel.kind === 'commit' ? sel.hash : sel.kind === 'compare' ? sel.to : ''
  const under = (anchor: string): ReactNode => {
    const jobs = assist.jobs.filter((j) => j.kind === 'ask' && j.ask?.scope === scope && j.ask.anchor === anchor)
    const open = asking?.anchor === anchor ? asking : null
    if (!jobs.length && !open) return null
    const here = anchor.split('#')[0]
    const wide = anchor === 'top' ? 'mx-6 my-2' : undefined
    return <>
      {jobs.map((j) => <Thread key={j.id} job={j} go={p.go} here={here} className={wide}
        onNote={(text) => void assist.addNote(text, j.ask?.about.kind === 'lines' ? { path: j.ask.about.path, line: j.ask.about.line }
          : j.ask?.about.kind === 'commit' ? { hash: j.ask.about.hash } : null)}
        onMore={() => j.ask && setAsking({ anchor, about: j.ask.about, title: j.ask.title })}
        onCancel={() => assist.cancel(j.id)} onClose={() => assist.forget(j.id)} />)}
      {open && <AskBox key={open.title} title={open.title} choice={assist.choice} className={wide}
        onClose={() => setAsking(null)} onAsk={(question, pick) => {
          assist.ask({ question, about: open.about, scope, anchor, title: open.title }, pick ?? undefined)
          setAsking(null)
        }} />}
    </>
  }
  const top = under('top')
  const pinsOf = (path: string, n: number) => (assist.notes?.notes ?? [])
    .filter((x) => isLine(x.place) && x.place.path === path && x.place.line === n).map((x) => ({ n: x.n, done: x.done }))
  const quote = (s: string) => s.length > 40 ? `${s.slice(0, 18)} ... ${s.slice(-14)}` : s
  const asks: Asking = {
    onAsk: (a) => setAsking({ anchor: a.anchor, about: { kind: 'lines', path: a.path, line: a.line, end: a.end, at,
      text: a.text, diff: a.diff || undefined }, title: a.text ? t('latex.history.detail.selectedText', { text: quote(a.text) })
      : a.line === a.end ? t('latex.history.detail.line', { line: a.line })
      : t('latex.history.detail.lines', { from: a.line, to: a.end }) }),
    onNote: (a) => p.onSpot({ id: `note-${Date.now()}`, mode: 'note',
      title: t('latex.history.detail.fileLine', { file: fileName(a.path), line: a.line }),
      about: { kind: 'lines', path: a.path, line: a.line, end: a.end }, place: { path: a.path, line: a.line } }),
    under, pins: pinsOf,
  }
  const askHead = (about: About, title: string) => () => setAsking({ anchor: 'top', about, title })

  const body = sel.kind === 'commit' && !commit ? null : failed ? <p className="px-6 py-10 text-center text-bad">{failed}</p>
    : !changes ? <div className="grid flex-1 place-items-center"><Spinner size={22} /></div>
    : pane === 'pdf' ? <PdfView where={where} main={p.main} root={state.root} clusterName={p.clusterName} current={p.pdf}
        from={pdfFrom} to={to} changes={changes} guard={(run) => p.guard(t('latex.history.detail.pdfBuild'), run)}
        onSource={(path, line) => p.onOpen(path, line)} notes={assist.notes?.notes ?? []} onPin={p.onPin}
        onSpot={p.onSpot} />
    : <DiffView changes={changes} layout={layout} onLayout={setLayout} onMore={more ? undefined : () => setMore(true)}
        asking={sel.kind === 'saved' ? undefined : asks}
        onOpen={(path, line) => p.onOpen(abs(path), line)} note={sel.kind === 'now' ? t('latex.history.detail.buildFilesLeftOut') : undefined}
        onPutBack={sel.kind === 'saved' ? putBack : undefined}
        sides={sel.kind === 'commit' && commit ? [<><HistoryIcon size={13} /> {t('latex.history.detail.before')}
          <code className="rounded bg-pill px-1.5 text-xs">{shortHash(from || commit.hash)}</code>
          {commits.find((c) => c.hash === from) && when(commits.find((c) => c.hash === from)!.time)}</>,
          <><Circle size={13} /> {t('latex.history.detail.after')} <code className="rounded bg-pill px-1.5 text-xs">{commit.short}</code>
          {when(commit.time)}</>] : sel.kind === 'saved' && version ? [<><Circle size={13} className="text-faint" />
          {' '}{t('latex.history.detail.savedVersion', { when: when(version.time, true) })}</>,
          <><Pencil size={13} /> {t('latex.history.detail.now')}</>] : undefined} />
  const switcher = <Segments value={pane} onChange={setPane} options={[['latex', t('latex.history.detail.latex')], ['pdf', t('latex.history.detail.pdf')]]} />
  return (
    <>
      {sel.kind === 'commit' && commit && <CommitHead commit={commit} switcher={switcher}
        onAsk={askHead({ kind: 'commit', hash: commit.hash }, t('latex.history.detail.commit', { hash: commit.short }))} />}
      {sel.kind === 'commit' && !commit && <div className="p-6 text-dim">{t('latex.history.detail.notInLast')}</div>}
      {sel.kind === 'now' && <NowHead {...p} switcher={switcher} />}
      {sel.kind === 'compare' && <CompareHead {...p} from={sel.from} to={sel.to} changes={changes} switcher={switcher}
        onAsk={askHead({ kind: 'range', frm: sel.from, to: sel.to }, sel.to
          ? t('latex.history.detail.changesFromTo', { from: shortHash(sel.from), to: shortHash(sel.to) })
          : t('latex.history.detail.changesSince', { from: shortHash(sel.from) }))} />}
      {sel.kind === 'saved' && version && <SavedHead {...p} version={version} changes={changes} switcher={switcher}
        onRestored={() => { p.onFiles(); void p.onRefresh().then(() => p.onSel({ kind: 'now' })) }} />}
      {sel.kind !== 'saved' && top && <div className="shrink-0 border-b border-line py-1">{top}</div>}
      {body}
    </>
  )
}
