import { PanelRightClose, PanelRightOpen, Plus, Trash2, X } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'

import { t } from '../../../i18n'
import { call } from '../../../rpc'
import type { TmuxSession } from '../../../types/terminals'
import type { Live } from '../../terminals/data'
import { SessionIcon } from '../../terminals/SessionIcon'
import type { Stopped } from '../../terminals/SessionMenu'
import { tabKey } from '../../terminals/tabKey'
import { setNotify } from '../../terminals/tabNotify'
import { close, openNew, openSession, type Tab } from '../../terminals/tabs'
import { TerminalView } from '../../terminals/TerminalView'
import { useTabs } from '../../terminals/useTabs'
import { AlertDialog } from '../../ui/AlertDialog'
import { Button } from '../../ui/Button'
import { IconButton } from '../../ui/IconButton'
import { Spinner } from '../../ui/Spinner'
import { useToast } from '../../useToast'
import { about } from './about'
import type { FolderSessions } from './folderSessions'
import { Note } from './Note'
import { TOGGLE_KEY, usePanelTabs } from './panel'
import { RunningMenu } from './RunningMenu'
import { listShown, rememberList } from './terminalList'

const MIN = 120

/** The folder's terminals under the editor: tmux sessions, so hiding the panel leaves them running. */
export function TerminalPanel({ cluster, live, folder, name, home, sessions, height, onHeight, onHide }: {
  cluster: string
  live: Live | null           // the cluster, when connected
  folder: string
  name: string                // the folder's name
  home: string
  sessions: FolderSessions
  height: number
  onHeight: (h: number, done: boolean) => void
  onHide: () => void
}) {
  const toast = useToast()
  useEffect(() => setNotify(toast), [toast])
  const { tabs } = useTabs()
  const panel = usePanelTabs(cluster, folder)
  const mine = panel.keys.map((k) => tabs.find((x) => x.key === k)).filter((x) => x !== undefined)
  const on = mine.find((x) => x.key === panel.current) ?? mine[mine.length - 1]
  // the list on the right can be hidden for a wider terminal; the ⌄ menu (RunningMenu) still switches terminals
  const [list, setList] = useState(listShown)
  const showList = (shown: boolean) => { rememberList(shown); setList(shown) }

  const open = (s: TmuxSession) => {
    openSession(cluster, s)
    panel.add(tabKey(cluster, s.name))
  }

  const start = (onNode: boolean) => {
    const taken = new Set([...sessions.here.map((s) => s.title), ...mine.map((x) => x.title)])
    let title = name
    for (let n = 2; taken.has(title); n++) title = `${name} ${n}`
    openNew(cluster, { name: title, node: onNode, folder, color: '' })
      .then((key) => { panel.add(key); setTimeout(sessions.refresh, 2000) })
      .catch((e: Error) => toast(t('code.terminal.couldNotOpen', { error: e.message }), { kind: 'error' }))
  }
  const node = live?.node ?? ''

  // the trash: an ended terminal just goes; a running one is stopped once you say so
  const [ending, setEnding] = useState<Item | null>(null)
  const end = (it: Item) => {
    if (it.tab && it.tab.ended) {
      close(it.key)
      panel.drop(it.key)
      return
    }
    setEnding(it)
  }
  const stop = (it: Item) => {
    if (it.tab) { close(it.key); panel.drop(it.key) }
    call<Stopped>('terminals.stop', { cluster, session: it.session, node: it.node, kind: it.kind })
      .then((got) => { if (got?.note) toast(got.note) })
      .catch((e: Error) => toast(t('code.terminal.couldNotStop', { name: it.title, error: e.message }), { kind: 'error' }))
      .finally(() => setTimeout(sessions.refresh, 500))
  }

  // drag the top edge to make it taller or shorter
  const box = useRef<HTMLDivElement>(null)
  const drag = (e: React.PointerEvent) => {
    e.preventDefault()
    const y0 = e.clientY
    const h0 = height
    const room = (box.current?.parentElement?.clientHeight ?? 600) - 140
    const size = (y: number) => Math.round(Math.max(MIN, Math.min(room, h0 + y0 - y)))
    const move = (m: PointerEvent) => onHeight(size(m.clientY), false)
    const up = (m: PointerEvent) => {
      onHeight(size(m.clientY), true)
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      document.body.style.cursor = ''
    }
    document.body.style.cursor = 'row-resize'
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }

  const openKeys = new Set(mine.map((x) => x.key))
  const listed = sessions.listed
  // the list: this folder's terminals, the open ones among them, then ones opened from other folders
  const items: Item[] = [
    ...sessions.here.map((x) => {
      const key = tabKey(cluster, x.name)
      return { key, title: x.title, session: x.name, node: x.node, kind: x.kind, agent: x.agent, s: x,
        tab: mine.find((x) => x.key === key) }
    }),
    ...mine.filter((m) => !sessions.here.some((x) => tabKey(cluster, x.name) === m.key)).map((m) => (
      { key: m.key, title: m.title, session: m.session, node: m.node, kind: m.kind, agent: '', tab: m })),
  ]
  const pick = (it: Item) => (it.tab ? panel.pick(it.key) : it.s && open(it.s))
  let body: ReactNode = null
  if (!on) {
    body = !live ? <Note>{t('code.terminal.connect')}</Note>
      : !listed?.listing && listed?.error ? <Note>{listed.error}</Note>
      : !listed?.listing ? <div className="grid h-full place-items-center"><Spinner /></div>
      : !listed.listing.has_tmux ? <Note>{t('code.terminal.noTmux')}</Note>
      : items.length ? <Note>{list ? t('code.terminal.pickRight') : t('code.terminal.pickMenu')}</Note>
      : (
        <div className="flex h-full flex-col items-center justify-center gap-3">
          <span className="text-dim">{t('code.terminal.nothingIn', { name })}</span>
          <Button size="sm" kind="primary" onClick={() => start(Boolean(node))}><Plus size={14} /> {t('code.terminal.new')}</Button>
        </div>
      )
  }

  return (
    <div ref={box} style={{ height, maxHeight: 'calc(100% - 140px)' }}
      className="relative flex shrink-0 flex-col border-t border-line bg-window">
      <div onPointerDown={drag} role="separator" aria-orientation="horizontal" aria-label={t('code.terminal.resize')}
        className="absolute inset-x-0 -top-1 z-10 h-2 cursor-row-resize" />
      <div className="flex h-9 shrink-0 items-center gap-0.5 pr-1">
        <span className="flex-1 truncate px-4 text-xs font-semibold tracking-wide text-dim uppercase">
          {on ? on.title : t('code.terminal.title')}</span>
        {items.length > 0 && <IconButton icon={list ? PanelRightClose : PanelRightOpen}
          label={list ? t('code.terminal.hideList') : t('code.terminal.showList')} small
          onClick={() => showList(!list)} />}
        <IconButton icon={Plus} label={t('code.terminal.newIn', { name })} small disabled={!live}
          onClick={() => start(Boolean(node))} />
        <RunningMenu sessions={sessions} folder={folder} name={name} home={home} node={node} disabled={!live}
          openKeys={openKeys} cluster={cluster} onOpen={open} onNew={start} />
        <IconButton icon={X} label={t('code.terminal.hide', { key: TOGGLE_KEY })} small onClick={onHide} />
      </div>
      <div className="flex min-h-0 flex-1">
        <div className="relative min-w-0 flex-1">
          {mine.map((x) => <TerminalView key={x.key} tab={x} shown={x.key === on?.key} plain />)}
          {body}
        </div>
        {list && items.length > 0 && (
          <div role="tablist" aria-orientation="vertical" className="flex w-[220px] shrink-0 flex-col gap-0.5
            overflow-y-auto border-l border-line p-1.5">
            {items.map((it) => {
              const sel = it.key === on?.key
              return (
                <div key={it.key} role="tab" aria-selected={sel} title={it.s ? about(it.s, folder, home) : it.title}
                  onClick={() => pick(it)}
                  className={`group flex h-8 shrink-0 cursor-pointer items-center gap-2 rounded-md pr-1 pl-2 text-sm ${
                    sel ? 'bg-selected text-text' : 'text-dim hover:bg-hover hover:text-text'}`}>
                  <SessionIcon agent={it.agent} session={it.session} size={14} />
                  <span className={`min-w-0 flex-1 truncate ${it.tab?.ended ? 'line-through' : ''}`}>{it.title}</span>
                  <span className="text-xs text-faint group-hover:hidden">{it.node || t('code.terminal.login')}</span>
                  <button type="button" aria-label={t('code.terminal.end', { name: it.title })} title={t('code.terminal.endTerminal')}
                    onClick={(e) => { e.stopPropagation(); end(it) }}
                    className="hidden size-6 shrink-0 place-items-center rounded text-dim group-hover:grid
                      hover:bg-hover hover:text-bad"><Trash2 size={14} /></button>
                </div>
              )
            })}
          </div>
        )}
      </div>
      {ending && (
        <AlertDialog title={t('code.terminal.endTitle', { name: ending.title })} keep={t('common.cancel')}
          act={t('code.terminal.endTerminal')}
          onClose={() => setEnding(null)} onAct={() => { const it = ending; setEnding(null); stop(it) }}>
          <p>{t('code.terminal.endNote')}</p>
        </AlertDialog>
      )}
    </div>
  )
}

/** One row of the list: a running session of this folder, an open terminal, or both. */
type Item = { key: string; title: string; session: string; node: string; kind: 'tmux' | 'screen'; agent: string
  s?: TmuxSession; tab?: Tab }
