import { FitAddon } from '@xterm/addon-fit'
import { Terminal } from '@xterm/xterm'

import { monoFamily, terminalSize } from '../../fonts'
import { t } from '../../i18n'
import { chromeProfilesListed, openLink } from '../app/openLink'
import { clickPath } from './pathClick'
import { tabNotify } from './tabNotify'
import { linksAt, pathsAt, type Found } from './wrappedLinks'
import type { Tab } from './tabs'
import { clipboardKeys, copyText, theme } from './xterm'

/** A link clicked in the terminal goes to the browser, is copied too, and a note says so: a click is never silent
 * (2026-12-04 owner, Ubuntu: "when I click nothing happend ... it is no annoying"), whether the browser came up behind
 * HPC Hub or not at all. With Chrome profiles to pick from, the picker shows instead of the note. */
export async function clickLink(url: string): Promise<void> {
  const opening = openLink(url)  // first, while the click still counts as yours
  const picker = chromeProfilesListed()
  const copied = await copyText(url)
  try {
    await opening
    if (!picker) tabNotify(t(copied ? 'terminals.links.openedCopied' : 'terminals.links.opened'))
  } catch (e) {
    const error = e instanceof Error ? e.message : String(e)
    tabNotify(copied ? t('terminals.links.notOpenedCopied') : t('terminals.links.couldNotOpen', { error }))
  }
}

type Fields = Pick<Tab, 'cluster' | 'session' | 'kind' | 'node' | 'title' | 'color'>

export function makeTab(key: string, fields: Fields): Tab {
  const term = new Terminal({
    fontFamily: monoFamily(), fontSize: terminalSize(),  // Settings (fonts.ts); changed later: tabStore.ts
    scrollback: 20000, cursorBlink: true, theme: theme(),
    windowsPty: navigator.userAgent.includes('Windows') ? { backend: 'conpty' } : undefined,
    // a link the program marked itself (OSC 8: Claude Code marks its login link so): xterm's own way asks with
    // confirm() and opens a window inside the app, which does nothing here, and it comes before the finder below
    linkHandler: { activate: (_e, url) => { void clickLink(url) } },
  })
  const fit = new FitAddon()
  term.loadAddon(fit)
  // links, also ones drawn over several rows or indented in a box (Claude's login link): wrappedLinks.ts. A file's path
  // too, on a cluster (a laptop terminal's files aren't on one): a click shows the file over the terminal
  // (2026-12-13 owner, of an .html file Claude wrote: "It should have option to click and show preview as well")
  term.registerLinkProvider({
    provideLinks(line, done) {
      const buf = term.buffer.active
      const row = (i: number) => buf.getLine(i)?.translateToString(false)
      const link = (f: Found, activate: () => void) => ({
        text: f.url,
        range: { start: { x: f.start.x, y: f.start.y + 1 }, end: { x: f.end.x, y: f.end.y + 1 } },
        decorations: { underline: true, pointerCursor: true },
        activate,
      })
      done([
        ...linksAt(row, term.cols, line - 1).map((f) => link(f, () => { void clickLink(f.url) })),
        ...(fields.cluster ? pathsAt(row, term.cols, line - 1).map((f) => link(f, () => clickPath(key, f.url))) : []),
      ])
    },
  })
  const el = document.createElement('div')
  el.className = 'h-full w-full'
  const tab: Tab = { key, ...fields, term, fit, el, argv: null, pty: null, ended: false, error: '', banners: [],
    lost: '', waiting: false, input: [], seen: new Set() }
  clipboardKeys(tab, tabNotify)
  return tab
}
