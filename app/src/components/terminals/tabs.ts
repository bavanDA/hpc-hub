import type { FitAddon } from '@xterm/addon-fit'
import type { Terminal } from '@xterm/xterm'

import { t } from '../../i18n'
import { call, on, type CallError } from '../../rpc'
import type { Session } from '../../types/clusters'
import type { Started } from '../../types/tools'
import type { Command, Link, Listing, NewTerminal, TmuxSession } from '../../types/terminals'
import { inTauri } from '../app/platform'
import { tabWindow } from '../app/windowNumber'
import { clusterLabel, isConnected } from '../clusters/store'
import { noted } from '../report/recent'
import { addBanner, banner, dismiss } from './banners'
import { chatAgent, continueLabel, endedNote } from './continueChat'
import { moveDraft } from '../chat/draft'
import { demoShell } from './demoShell'
import { dropHistory } from './history/view'
import { makeTab } from './makeTab'
import { ptyClose, ptyOpen, ptyResize, ptyWrite } from './pty'
import { lookedAt, nextStep } from './reattach'
import { scanLinks } from './scanLinks'
import { screenText } from './screenText'
import { nextCurrent, tabKey } from './tabKey'
import { changed, getState, getTab, select, subscribe } from './tabStore'
import { askMain } from './window/ask'
import { noteReplaced } from './workspace/sync'
import { chatTeller } from '../multirun/chatTabs'

// the run of a tab's terminal that counts: one let go of (or started again) while it was still opening must close
const runs = new WeakMap<Tab, object>()

export type Banner = { id: string; text: string; meta?: string; button?: string; action?: () => void; cluster?: string }

export type Tab = {
  key: string  // "<cluster>/<tmux session>", or "log/<n>" for a command that is not a session
  cluster: string
  session: string  // "" for logs
  kind: 'tmux' | 'screen'
  node: string
  title: string
  color: string
  term: Terminal
  fit: FitAddon
  el: HTMLDivElement  // xterm's home; moved into the page while it is shown
  argv: string[] | null
  pty: number | null
  ended: boolean
  error: string
  banners: Banner[]
  lost: string  // id of the banner about its lost connection
  waiting: boolean  // attaches again when its cluster signs in
  input: { dispose: () => void }[]  // the keyboard and resize hooks of the running PTY
  seen: Set<string>
  onLink?: (link: Link) => void  // the code that opened it wants its links too (VS Code)
  out?: string  // shown in a window of its own (window/tabWindow.ts): that window's label
}

let logs = 0

// a chat's hpchub requests are read every 3 s while its tab is open (multirun/chatTabs.ts)
const tellChats = chatTeller((clusters) => {
  call('multirun.chats', { clusters }).catch(noted('Could not tell the backend which clusters have chats open'))
})
// not from a tab's own window: the main one still has that tab, and says them all
const stopTelling = tabWindow ? () => {} : subscribe(() => tellChats(getState().tabs))
import.meta.hot?.dispose(stopTelling)

const add = (tab: Tab) => changed({ tabs: [...getState().tabs, tab], current: tab.key })

/** Attach to a session from the list (or show its tab if it is open). */
export function openSession(cluster: string, s: TmuxSession) {
  const key = tabKey(cluster, s.name)
  if (getTab(key)) return select(key)
  const tab = makeTab(key, { cluster, session: s.name, kind: s.kind, node: s.node, title: s.title, color: s.color })
  add(tab)
  command(tab, { cluster, session: s.name, node: s.node, kind: s.kind })
}

/** A new tmux terminal. Answers its tab key once the cluster said its name. */
export async function openNew(cluster: string, spec: NewTerminal): Promise<string> {
  const c = await call<Command>('terminals.command', { cluster, new: spec })
  return openTmux(cluster, { ...c, title: c.title ?? spec.name, color: c.color ?? spec.color })
}

/** A tmux session whose command line the backend made (agents, Ask all), or its tab if it is open. */
export function openTmux(cluster: string, c: Command): string {
  const key = tabKey(cluster, c.name)
  if (getTab(key)) { select(key); return key }
  const tab = makeTab(key, { cluster, session: c.name, kind: 'tmux', node: c.node, title: c.title ?? c.name,
    color: c.color ?? '' })
  add(tab)
  tab.argv = c.argv
  start(tab)
  return key
}

/** Any other command in a tab of its own (VS Code jobs, logs): stays until you close it. Answers its key. */
export function openCommand(title: string, argv: string[], color = '', node = '', cluster = '',
  onLink?: (link: Link) => void): string {
  const tab = makeTab(`log/${++logs}`, { cluster, session: '', kind: 'tmux', node, title, color })
  tab.onLink = onLink
  add(tab)
  tab.argv = argv
  start(tab)
  return tab.key
}

function command(tab: Tab, params: Record<string, unknown>) {
  call<Command>('terminals.command', params)
    .then((c) => { tab.argv = c.argv; start(tab) })
    .catch((e: Error) => fail(tab, e.message))
}

function fail(tab: Tab, text: string) {
  tab.error = text
  tab.ended = true
  tab.term.write(`\r\n\x1b[31m${text}\x1b[0m\r\n`)
  changed()
}

function lostNote(tab: Tab, text: string, button?: string, action?: () => void, cluster?: string) {
  if (tab.lost) dismiss(tab, tab.lost)
  banner(tab, text, button, action)
  const note = tab.banners[tab.banners.length - 1]
  note.cluster = cluster
  tab.lost = note.id
  changed()
}

export function attachAgain(tab: Tab, node = tab.node) {
  tab.ended = false
  tab.error = ''
  tab.waiting = false
  tab.node = node
  if (tab.lost) dismiss(tab, tab.lost)
  tab.lost = ''
  changed()
  command(tab, { cluster: tab.cluster, session: tab.session, node, kind: tab.kind })
}

const stillOpen = (tab: Tab) => getState().tabs.includes(tab) && tab.pty === null && tab.ended

/** Its connection ended: the cluster gone (wait for it), or only this tab (attach), or the session is over. */
async function afterExit(tab: Tab, code: number, ranFor: number, tries = 6) {
  // its node is asked too: it may not be among your jobs' nodes when squeue doesn't answer
  const listing = await call<Listing>('terminals.list', { cluster: tab.cluster, node: tab.node })
    .catch(() => null)  // quiet: rpc.ts keeps the failed call
  if (!stillOpen(tab)) return
  const found = listing?.sessions.find((s) => s.name === tab.session)
  const looked = !!listing && (!!found || lookedAt(listing, tab.node))
  // no answer: the app hasn't noticed the lost link yet, or the node was busy; ask again
  if (!looked && tries > 0 && isConnected(tab.cluster)) {
    setTimeout(() => void afterExit(tab, code, ranFor, tries - 1), 5000)
    return
  }
  const step = nextStep(listing !== null, looked, !!found, code, ranFor)
  if (step === 'attach') return attachAgain(tab, found?.node)
  if (step === 'unsure') {  // 2026-11-23: "This session has ended" while it ran on, its node slow to answer
    return lostNote(tab, `Connection ended. ${tab.node || clusterLabel(tab.cluster)} didn't answer, so HPC Hub `
      + "can't tell whether this session still runs.", 'Attach again', () => attachAgain(tab))
  }
  if (step === 'gone') {
    const note = endedNote(tab.session)
    return lostNote(tab, note.text, note.button, note.button ? () => void continueChat(tab) : undefined)
  }
  if (step === 'offer') {
    return lostNote(tab, 'You left this session. It is still running.', 'Attach again', () => attachAgain(tab, found?.node))
  }
  tab.waiting = true
  const name = clusterLabel(tab.cluster)
  lostNote(tab, `${name} disconnected. Your session should still be running there.`, `Reconnect to ${name}`, undefined,
    tab.cluster)
}

/** Claude or ChatGPT again on the ended tab's chat, in its folder: its new tab takes this one's place. */
export async function continueChat(tab: Tab) {
  if (tabWindow) return askMain({ what: 'chat' })  // its new tab belongs to the main window
  const { cluster, session, title } = tab
  const agent = chatAgent(session) || 'claude'
  lostNote(tab, 'Continuing the chat. If its job ended, this waits for a compute node first.')
  try {
    const at = await call<{ chat_id: string; folder: string }>('chat.where', { cluster, session, title })
      .catch((e: CallError) => { if (e.kind === 'chat-not-saved') return null; throw e })
    const c = at ? await call<Started>('tools.agent_start', { cluster, agent, folder: at.folder,
      chat_id: at.chat_id, label: continueLabel(title) })
      : await call<Command>('workspace.bring_back', { cluster, session, message: '' })  // a new one in its folder
    if (!at) noteReplaced(cluster, c.name, session)  // a chat resumed is known by its id
    moveDraft(cluster, session, c.name)  // what was in its message box, not sent
    close(tab.key)
    openTmux(cluster, c)
    const folder = 'new_chat' in c && c.new_chat
    if (folder) addBanner(tabKey(cluster, c.name), t('terminals.bringBack.newChat', { folder }))
  } catch (e) {
    if (!getState().tabs.includes(tab)) return
    lostNote(tab, `Could not continue: ${e instanceof Error ? e.message : String(e)}`, 'Try again',
      () => void continueChat(tab))
  }
}

on('session', (d) => {
  const s = d as Session
  if (!s.connected) return
  wake(s.id)  // signed in again after the sleep
  for (const tab of getState().tabs) {
    if (tab.cluster === s.id && tab.waiting) {
      tab.waiting = false
      void afterExit(tab, 255, Infinity)  // the session may have ended while it was away
    }
  }
})

/** The size goes to the session only once it has settled: every change makes an agent (Claude, Codex) redraw its
 * screen, and the tmux on many clusters (3.2) keeps each redrawn screen in the history, so dragging the window's edge
 * left the same answer there over and over at different widths. */
const SETTLE_MS = 300
const sizing = new WeakMap<Tab, { timer?: ReturnType<typeof setTimeout>; sent: string }>()
function sendSize(tab: Tab, cols: number, rows: number) {
  const s = sizing.get(tab) ?? { sent: '' }
  sizing.set(tab, s)
  clearTimeout(s.timer)
  s.timer = setTimeout(() => {
    const size = `${cols}x${rows}`
    if (tab.pty === null || size === s.sent) return
    s.sent = size
    ptyResize(tab.pty, cols, rows).catch(noted('Could not resize a terminal'))
  }, SETTLE_MS)
}

/** Runs the command once the tab is on screen (so its size is known). */
export function start(tab: Tab) {
  if (!tab.argv || tab.pty !== null || !tab.el.isConnected || tab.ended) return
  const argv = tab.argv
  tab.argv = null
  tab.fit.fit()
  const { term } = tab
  if (!inTauri) {
    tab.pty = 0
    demoShell(tab, (text) => scanLinks(tab, text))
    return
  }
  let pending: number | undefined
  let over = false
  const run = {}
  runs.set(tab, run)
  const began = Date.now()
  ptyOpen(argv, term.cols, term.rows, {
    data: (bytes) => {
      term.write(bytes)
      clearTimeout(pending)
      pending = setTimeout(() => scanLinks(tab, screenText(term.buffer.active)), 700)
    },
    exit: (code) => {
      over = true
      if (runs.get(tab) !== run) return
      tab.ended = true
      tab.pty = null
      tab.input.splice(0).forEach((h) => h.dispose())
      if (!tab.session) return banner(tab, 'Session ended. Close this tab, or open it again from the list.')
      lostNote(tab, 'Connection ended. Checking this session…')
      void afterExit(tab, code, Date.now() - began)
    },
  }).then((id) => {
    if (!getState().tabs.includes(tab)) return ptyClose(id)  // closed while it was starting
    if (over) return  // it ended before ptyOpen answered
    if (runs.get(tab) !== run) return ptyClose(id)  // let go of while it was starting: a window of its own has it
    tab.pty = id
    tab.input = [
      term.onData((d) => {
        if (tab.pty !== null) ptyWrite(tab.pty, d).catch(noted('Could not send what was typed to a terminal'))
      }),
      term.onResize(({ cols, rows }) => sendSize(tab, cols, rows)),
    ]
    changed()
  }).catch((e) => { if (runs.get(tab) === run) fail(tab, `Could not start the terminal: ${e}`) })
}

/** Detach (tmux keeps it running) and forget the tab. */
export function close(key: string) {
  const tab = getTab(key)
  if (!tab) return
  if (tab.pty) ptyClose(tab.pty).catch(noted('Could not close a terminal'))
  tab.pty = null
  tab.term.dispose()
  dropHistory(key)
  const { tabs, current } = getState()
  changed({ tabs: tabs.filter((t) => t.key !== key), current: nextCurrent(tabs.map((t) => t.key), key, current) })
}

export function update(key: string, fields: Partial<Pick<Tab, 'title' | 'color'>>) {
  const tab = getTab(key)
  if (tab) Object.assign(tab, fields)
  changed()
}

/** Just before the laptop sleeps (api/sleep_watch.py; Linux, Windows and macOS): each cluster terminal stops
 * showing its tmux session,
 * so the cluster has no output to send while nobody can answer, and keeps the login longer (about 15 minutes with
 * output waiting, 30 or more without; then waking needs a new login and Duo). The sessions run on. */
const napping = new WeakSet<Tab>()

const SLEEP_NOTE = 'Paused while the laptop sleeps. It comes back when you do.'

/** note: what the paused tab says (the phone app pauses them while it is out of sight, mobile/src/parts/away.ts). */
export function sleepNow(tabs: Tab[] = getState().tabs, note: string = SLEEP_NOTE): Promise<unknown> {
  const closing: Promise<unknown>[] = []
  for (const tab of tabs) {
    if (!tab.session || tab.pty === null || tab.ended) continue
    napping.add(tab)
    closing.push(letGo(tab, note))
  }
  return Promise.allSettled(closing)
}

/** The tab stops showing its session, which runs on: attachAgain shows it again. note: what the tab says meanwhile,
 * with a button when there is something to do about it. */
export function letGo(tab: Tab, note: string, button?: string, action?: () => void): Promise<void> {
  const id = tab.pty
  runs.delete(tab)
  tab.argv = null
  tab.pty = null  // closing takes its exit handler away, so the tab is set as ended here
  tab.ended = true
  tab.input.splice(0).forEach((h) => h.dispose())
  const closed = id !== null ? ptyClose(id).catch(noted('Could not close a terminal')).then(() => {}) : Promise.resolve()
  lostNote(tab, note, button, action)
  return closed
}

/** The cluster's login answered after waking, or it signed in again: its paused terminals attach again. */
export function wake(cluster: string, tabs: Tab[] = getState().tabs) {
  for (const tab of tabs) {
    if (tab.cluster !== cluster || !napping.has(tab)) continue
    napping.delete(tab)
    if (tab.pty === null && getState().tabs.includes(tab)) attachAgain(tab)
  }
}

on('sleeping', () => {
  void sleepNow().finally(() => {
    call('app.ready_to_sleep').catch(() => {})  // quiet: rpc.ts keeps the failed call
  })
})
on('awake', (d) => wake((d as { cluster: string }).cluster))
