import { t } from '../../i18n'
import { call } from '../../rpc'
import type { FileState } from '../../types/code'
import type { Link } from '../../types/terminals'
import { openLink } from '../app/openLink'
import { inTauri } from '../app/platform'
import { openHere as openSaved } from '../files/local'
import type { ChatEvent } from '../chat/model'
import { resolve } from '../chat/paths'
import { banner, replaceBanner } from './banners'
import { betterPagePath, linkBanner, mayHaveLinks, pageName, samePage } from './linkBanner'
import { formatUpdated, freshLines, listenToChats, newestNamed, writtenPage } from './pageBar'
import { tabNotify } from './tabNotify'
import type { Tab } from './tabs'
import { copyText } from './xterm'

/** A page on the cluster opens in this computer's browser: its port comes here over the connection (once per
 * page and tab; the link keeps its path and token). */
function openHere(tab: Tab, url: string) {
  const known = forwarded.get(tab.key + url)
  if (known) return openLink(known)
  tabNotify(t('terminals.links.opening'))
  call<string>('tools.forward', { cluster: tab.cluster, url, node: tab.node })
    .then((here) => { forwarded.set(tab.key + url, here); openLink(here) })
    .catch((e: Error) => tabNotify(t('terminals.links.couldNotOpen', { error: e.message })))
}

const forwarded = new Map<string, string>()

/** An .html file the terminal named comes here with the files it uses (Downloads/HPC Hub/<cluster>/pages), fresh
 * each time, and opens in this computer's browser. A relative path is in the session's folder. */
async function openPage(tab: Tab, path: string) {
  tabNotify(t('terminals.links.opening'))
  try {
    const here = await call<string>('terminals.page', { cluster: tab.cluster, path, session: tab.session, node: tab.node })
    if (!inTauri) return tabNotify(t('terminals.links.savedTo', { path: here }))
    await openSaved(here)
  } catch (e) {
    tabNotify(t('terminals.links.couldNotOpen', { error: (e as Error).message ?? String(e) }))
  }
}

const pages = new WeakMap<Tab, Map<string, string>>()  // a tab's pages: file name -> the best path to it
function pagesOf(tab: Tab) {
  let known = pages.get(tab)
  if (!known) pages.set(tab, (known = new Map()))
  return known
}

/** A page's name keeps the path that says the most, whichever ways it is named (docs/r.html, then the full path).
 * fresh: the agent just wrote or named it, so another file of the same name (a/index.html, then b/index.html) is
 * the one the bar opens now. */
function learnPage(tab: Tab, path: string, fresh = false) {
  const known = pagesOf(tab)
  const name = pageName(path)
  const was = known.get(name)
  known.set(name, !was || (fresh && !samePage(was, path)) ? path : betterPagePath(was, path))
}

const pageBars = new WeakMap<Tab, { id: string; name: string }>()  // a tab's one page bar (pageBar.ts)
const tabCwds = new WeakMap<Tab, string>()

/** Fetch the file's real mtime on the cluster and update the active page banner's timestamp when available. */
function refreshPageTime(tab: Tab, barId: string, path: string, b: { text: string; button: string }, open: () => void) {
  if (!tab.cluster) return
  const cwd = tabCwds.get(tab) ?? ''
  const statPath = path.startsWith('/') || path.startsWith('~/') ? path : cwd ? resolve(path, cwd) : ''
  if (!statPath) return
  call<FileState[]>('code.stat', { cluster: tab.cluster, paths: [statPath] })
    .then((rows) => {
      const mtime = rows?.[0]?.exists ? rows[0].mtime : 0
      if (!mtime || pageBars.get(tab)?.id !== barId) return
      const nextId = replaceBanner(tab, barId, b.text, b.button, open, formatUpdated(mtime * 1000))
      pageBars.set(tab, { id: nextId, name: pageName(path) })
    })
    .catch(() => {})  // quiet: local update time is already shown on the bar
}

/** The agent just wrote or named this page: the tab's page bar shows it, in the place of an older page's bar, and
 * comes back if you closed it. Re-editing the same page refreshes the last-updated time so edits are noticeable.
 * wrote: false when a reply only named it (Chat view): the bar keeps the time it had, and the file's own time on the
 * cluster (code.stat) says when it changed; a mention is no edit. The terminal can't tell a write from a mention. */
export function showPage(tab: Tab, path: string, wrote = true) {
  learnPage(tab, path, true)
  const name = pageName(path)
  const bar = pageBars.get(tab)
  const b = linkBanner({ kind: 'page', url: path, code: '', host: '', port: 0 }, false)!
  const best = pagesOf(tab).get(name) ?? path
  const open = () => openPage(tab, pagesOf(tab).get(name) ?? path)
  const kept = bar && bar.name === name ? tab.banners.find((x) => x.id === bar.id)?.meta : undefined
  const meta = wrote ? formatUpdated(Date.now()) : kept
  const id = bar ? replaceBanner(tab, bar.id, b.text, b.button, open, meta) : banner(tab, b.text, b.button, open, meta)
  pageBars.set(tab, { id, name })
  refreshPageTime(tab, id, best, b, open)
}

/** New Chat view events (pageBar.ts chatRead): the page the latest of them wrote or named gets the bar. A reply
 * naming a page is read the way the terminal's text is (terminals.links). */
export async function chatPages(tab: Tab, events: ChatEvent[], cwd = '') {
  if (cwd) tabCwds.set(tab, cwd)
  const named: string[] = []
  let lastWrote = false  // the newest page came from a Write or Edit, not a reply naming it
  for (const e of events) {
    const wrote = writtenPage(e)
    if (wrote) { named.push(wrote); lastWrote = true }
    else if (e.kind === 'text' && mayHaveLinks(e.text)) {
      try {
        const found = await call<Link[]>('terminals.links', { text: e.text, node: tab.node })
        const pages = found.filter((l) => l.kind === 'page').map((l) => l.url)
        named.push(...pages)
        if (pages.length) lastWrote = false
      } catch { /* quiet: a reply we couldn't read for pages: the next one may say */ }
    }
  }
  named.forEach((p) => learnPage(tab, p))  // the bar opens the fullest path any of them gave
  if (named.length) showPage(tab, named[named.length - 1], lastWrote)
}
listenToChats((tab, events, cwd) => { void chatPages(tab, events, cwd) })

const screens = new WeakMap<Tab, Map<string, number>>()  // the page lines on a tab's screen at its last look

/** Links the terminal printed (VS Code tunnel, device sign-in...) become banners, once each. Pages share one bar:
 * the page named on the newest line on screen (pageBar.ts freshLines says which lines are new). */
export async function scanLinks(tab: Tab, text: string) {
  const { fresh, counts } = freshLines(screens.get(tab), text)
  screens.set(tab, counts)
  if (!mayHaveLinks(text)) return
  let found: Link[]
  try {
    found = await call<Link[]>('terminals.links', { text, node: tab.node })
  } catch {  // quiet: rpc.ts keeps the failed call; the next output tries again
    return
  }
  const named = found.filter((l) => l.kind === 'page').map((l) => l.url)
  named.forEach((p) => learnPage(tab, p))
  for (const link of found) {
    if (link.kind === 'page') continue
    const id = link.url + link.code
    if (tab.seen.has(id)) continue
    tab.seen.add(id)
    const copied = link.kind === 'device-login' && link.code ? await copyText(link.code) : false
    const b = linkBanner(link, copied, tab.node || t('terminals.links.theLoginNode'))
    if (b) {
      banner(tab, b.text, b.button, b.copy
        ? () => copyText(link.code).then((ok) => tabNotify(ok ? t('terminals.links.codeCopied') : t('common.couldNotCopy')))
        : b.forward ? () => openHere(tab, link.url)
        : () => openLink(link.url))
    }
    tab.onLink?.(link)
  }
  const newest = newestNamed(named, fresh)
  if (newest) showPage(tab, newest)
}
