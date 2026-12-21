// 2026-11-29, owner: download the open file with its own name, and see an .html file in the browser from Code.
import { describe, expect, it } from 'vitest'

import { t } from '../../../i18n'
import code from '../../../pages/Code.tsx?raw'
import bar from './FileBar.tsx?raw'
import { isPage } from './here'
import tree from './Tree.tsx?raw'
import pane from './TreePane.tsx?raw'
import hook from './useHere.ts?raw'
import menu from './useTreeMenu.tsx?raw'

describe('a page the browser shows', () => {
  it('is .html or .htm, in any case', () => {
    expect(isPage('/project/lab/jdoe/survey/report.html')).toBe(true)
    expect(isPage('/home/jdoe/site/about.HTM')).toBe(true)
  })
  it('not a look-alike', () => {
    for (const p of ['/home/jdoe/report.md', '/home/jdoe/a.html.bak', '/home/jdoe/my.htmlx', '/home/jdoe/html'])
      expect(isPage(p)).toBe(false)
  })
})

describe("the tree's right-click menu on a page", () => {
  it('has Open in browser and Download, wired to the page', () => {
    expect(tree).toContain('menu.show(ev, path, e)')
    expect(menu).toContain('browse: () => onBrowse?.(path)')
    expect(menu).toContain('download: () => onDownload?.(path)')
    expect(pane).toContain('onBrowse={onBrowse} onDownload={onDownload}')
  })
})

describe('the bar over the open file', () => {
  it('has Open in browser for a page, and Download for any file', () => {
    expect(bar).toMatch(/\{isPage\(file\.path\) && \(\s*<Button size="sm" kind="ghost" onClick=\{onBrowse\}/)
    expect(bar).toContain("<IconButton icon={Download} label={t('code.fileBar.download')} small onClick={onDownload} />")
    expect(t('code.fileBar.download')).toBe('Download to this computer')
  })
  it('Code wires both, and saves unsaved edits first so what comes is what you see', () => {
    expect(code).toContain("onBrowse={() => void toHere('browse', file.cluster, file.path)}")
    expect(code).toContain("onDownload={() => void toHere('download', file.cluster, file.path)}")
    expect(code).toContain("onBrowse={(p) => void toHere('browse', cluster, p)}")
    expect(code).toContain('isDirty(file) && !(await save())) return')
  })
})

// The mutation job's Stryker rewrites a changed file in place (catches.guard.test.ts): its text is then not the
// source, so these checks of the source's text wait for the plain file. Stryker's file starts with its own header
// (// @ts-nocheck, then its stryNS_9fa48 function): a source that only mentions the marker is still checked
const STRYKER_HEADER = /^\/\/ @ts-nocheck\n(?:\/\/[^\n]*\n)*function stryNS_9fa48\(/
const instrumented = (text: string) => STRYKER_HEADER.test(text)

describe.skipIf(instrumented(hook))('to this computer', () => {
  it('Download keeps the file its own name in Downloads/HPC Hub/<cluster>, with Show in folder', () => {
    expect(hook).toContain("call<{ id: string; path: string }>('files.download',")
    expect(hook).toContain('{ cluster, remote_path: path, local_dir: await openFolder(cluster) })')
    expect(hook).not.toContain('name:')
    expect(hook).toContain("label: t('code.here.showInFolder')")
    expect(t('code.here.showInFolder')).toBe('Show in folder')
    expect(hook).toContain("call('files.show_here', { path })")
  })
  it('Open in browser brings the page and its files, then opens it with the default browser', () => {
    expect(hook).toContain("call<string>('terminals.page', { cluster, path })")
    expect(hook).toContain('if (inTauri) await openPage(here)')
  })
})

describe('the mutation job\'s instrumented file', () => {
  it('is told apart by the header Stryker puts first, not by its marker anywhere in the text', () => {
    expect(instrumented('// @ts-nocheck\nfunction stryNS_9fa48() {}\nconst a = stryMutAct_9fa48("1") ? 0 : 1')).toBe(true)
    expect(instrumented("const note = 'stryMutAct_9fa48 is the marker'\nexport const a = 1")).toBe(false)
  })
})
