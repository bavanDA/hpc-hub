import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { ChatEvent } from '../chat/model'
import type { Link } from '../../types/terminals'
import { chatRead, formatUpdated, freshEvents, freshLines, newestNamed, writtenPage } from './pageBar'

// The backend's link finder, faked: every *.html word is a page; a vscode.dev tunnel link is a tunnel
const h = vi.hoisted(() => ({ opened: [] as string[], mtime: 0 }))
vi.mock('../../rpc', () => ({
  call: vi.fn(async (method: string, args: { text?: string; path?: string; paths?: string[] }) => {
    if (method === 'terminals.page') { h.opened.push(args.path!); return '/tmp/x.html' }
    if (method === 'code.stat') return (args.paths ?? []).map((p) => ({ path: p, exists: h.mtime > 0, mtime: h.mtime, size: 100, sha: 'x' }))
    if (method !== 'terminals.links') throw new Error(method)
    const out: Partial<Link>[] = []
    for (const m of (args.text ?? '').matchAll(/https:\/\/vscode\.dev\/tunnel\/([\w-]+)/g)) {
      out.push({ kind: 'tunnel', url: m[0], code: '', tunnel: m[1] })
    }
    const seen = new Set<string>()
    for (const m of (args.text ?? '').matchAll(/[\w./~-]+\.html?\b/g)) {
      if (!seen.has(m[0])) { seen.add(m[0]); out.push({ kind: 'page', url: m[0], code: '' }) }
    }
    return out
  }),
}))
vi.mock('../app/openLink', () => ({ openLink: () => {} }))
vi.mock('../app/platform', () => ({ inTauri: true }))
vi.mock('../files/local', () => ({ openPage: async () => {} }))
vi.mock('./tabStore', () => ({ changed: () => {}, getTab: () => undefined }))
vi.mock('./tabNotify', () => ({ tabNotify: () => {} }))
vi.mock('./xterm', () => ({ copyText: async () => true }))

const { chatPages, scanLinks } = await import('./scanLinks')
const { dismiss } = await import('./banners')
type Tab = Parameters<typeof scanLinks>[0]

let tab: Tab
const bars = () => tab.banners.map((b) => b.text)
const pageBars = () => bars().filter((x) => x.startsWith('Web page'))

beforeEach(() => {
  h.opened = []
  h.mtime = 0
  tab = { key: 'wulver/hpchub-claude-1-ab12cd34', cluster: 'wulver', session: 'hpchub-claude-1-ab12cd34', node: 'n0042',
    banners: [], seen: new Set() } as unknown as Tab
})

const text = (id: string, said: string): ChatEvent => ({ kind: 'text', id, text: said })
const tool = (id: string, name: string, input: Record<string, unknown>): ChatEvent => ({ kind: 'tool', id, name, input })

describe('the page bar', () => {
  it('shows the page the agent just updated, not an older one (the owner case)', async () => {
    await scanLinks(tab, 'Wrote reports/big_datasets.html')
    expect(pageBars()).toEqual(['Web page big_datasets.html'])
    await chatPages(tab, [
      tool('t1', 'Edit', { file_path: '/scratch/jdoe/proj/reports/split_trees/trees.html', old_string: 'a', new_string: 'b' }),
      text('m1', 'The hyperparameter counts are now in reports/split_trees/trees.html'),
    ])
    expect(pageBars()).toEqual(['Web page trees.html'])
    tab.banners[0].action!()
    await Promise.resolve()
    expect(h.opened).toEqual(['/scratch/jdoe/proj/reports/split_trees/trees.html'])  // the path that says the most
  })

  it('a newer page named in the terminal takes the older one\'s bar', async () => {
    await scanLinks(tab, 'Wrote reports/big_datasets.html')
    await scanLinks(tab, 'Wrote reports/big_datasets.html\n⏺ Update(reports/split_trees/trees.html)')
    expect(pageBars()).toEqual(['Web page trees.html'])
  })

  it('a closed page bar comes back when the page is named again', async () => {
    await chatPages(tab, [tool('t1', 'Write', { file_path: 'site/index.html', content: '<p>' })])
    dismiss(tab, tab.banners[0].id)
    expect(pageBars()).toEqual([])
    await chatPages(tab, [tool('t2', 'Edit', { file_path: 'site/index.html', old_string: 'a', new_string: 'b' })])
    expect(pageBars()).toEqual(['Web page index.html'])
  })

  it('a closed bar comes back on a new terminal line, not on the same screen scanned again', async () => {
    const screen = '⏺ Write(site/index.html)\n✻ Working… (3s)'
    await scanLinks(tab, screen)
    dismiss(tab, tab.banners[0].id)
    await scanLinks(tab, screen.replace('3s', '4s'))  // the same text still on screen, 700 ms later
    await scanLinks(tab, screen)
    expect(pageBars()).toEqual([])
    await scanLinks(tab, `${screen}\n⏺ Update(site/index.html)`)
    expect(pageBars()).toEqual(['Web page index.html'])
  })

  it('the same page named again while its bar is up stays one bar; only a new write moves its updated time', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(new Date(2026, 11, 17, 14, 10, 5))
      await chatPages(tab, [tool('t1', 'Write', { file_path: 'a.html', content: '' })])
      const firstMeta = tab.banners[0].meta
      expect(firstMeta).toMatch(/^Updated /)
      vi.setSystemTime(new Date(2026, 11, 17, 14, 10, 42))
      await chatPages(tab, [text('m1', 'Open a.html to see it')])  // named, not changed: the time stays
      expect(pageBars()).toEqual(['Web page a.html'])
      expect(tab.banners[0].meta).toBe(firstMeta)
      await chatPages(tab, [tool('t2', 'Edit', { file_path: 'a.html' })])  // written again: the time moves
      expect(pageBars()).toEqual(['Web page a.html'])
      expect(tab.banners[0].meta).toMatch(/^Updated /)
      expect(tab.banners[0].meta).not.toBe(firstMeta)
    } finally {
      vi.useRealTimers()
    }
  })

  it('a page only named in a reply shows no made-up updated time', async () => {
    await chatPages(tab, [text('m1', 'Open b.html to see it')])
    expect(pageBars()).toEqual(['Web page b.html'])
    expect(tab.banners[0].meta).toBeUndefined()
  })

  it('uses the file mtime from code.stat when available on the cluster', async () => {
    const fixed = new Date(2026, 11, 16, 9, 30, 0).getTime()
    h.mtime = Math.floor(fixed / 1000)
    await chatPages(tab, [tool('t1', 'Edit', { file_path: '/proj/lessons.html' })], '/proj')
    await vi.waitFor(() => expect(tab.banners[0].meta).toBe(formatUpdated(fixed)))
  })

  it('a Chat view read hands its new events to the bar, and only those', async () => {
    const old = tool('t1', 'Write', { file_path: 'old.html', content: '' })
    chatRead(tab, [], [old])
    await vi.waitFor(() => expect(pageBars()).toEqual(['Web page old.html']))
    dismiss(tab, tab.banners[0].id)
    chatRead(tab, [old], [old])  // the same chat read again: nothing new
    await new Promise((r) => setTimeout(r, 0))
    expect(pageBars()).toEqual([])
  })

  it('another page of the same name opens the one just written', async () => {
    await chatPages(tab, [tool('t1', 'Write', { file_path: '/scratch/jdoe/proj/runs/long_name/index.html' })])
    await chatPages(tab, [tool('t2', 'Write', { file_path: '/scratch/jdoe/proj/web/index.html' })])
    tab.banners[0].action!()
    await Promise.resolve()
    expect(h.opened).toEqual(['/scratch/jdoe/proj/web/index.html'])
  })

  it('leaves the other bars alone', async () => {
    await scanLinks(tab, 'Open https://vscode.dev/tunnel/jdoe-box/home\nWrote one.html')
    await scanLinks(tab, 'Open https://vscode.dev/tunnel/jdoe-box/home\nWrote one.html\nWrote two.html')
    expect(bars()).toEqual(['VS Code is ready (tunnel jdoe-box)', 'Web page two.html'])
    dismiss(tab, tab.banners[1].id)
    await chatPages(tab, [tool('t1', 'Write', { file_path: 'three.html', content: '' })])
    expect(bars()).toEqual(['VS Code is ready (tunnel jdoe-box)', 'Web page three.html'])
  })
})

describe('what counts as a page written or named', () => {
  it('file writes of .html pages, by any agent', () => {
    expect(writtenPage(tool('1', 'Write', { file_path: 'r/a.html' }))).toBe('r/a.html')
    expect(writtenPage(tool('1', 'MultiEdit', { file_path: 'a.HTM' }))).toBe('a.HTM')
    expect(writtenPage(tool('1', 'Patch', { file_path: 'a.html', change: 'update' }))).toBe('a.html')
    expect(writtenPage(tool('1', 'Patch', { file_path: 'a.html', change: 'delete' }))).toBe('')
    expect(writtenPage(tool('1', 'Patch', { file_path: 'a.txt', change: 'update', move_path: 'b.html' }))).toBe('b.html')
    expect(writtenPage(tool('1', 'Read', { file_path: 'a.html' }))).toBe('')
    expect(writtenPage(tool('1', 'Write', { file_path: 'a.py' }))).toBe('')
  })

  it('only events the view had not seen', () => {
    const a = text('1', 'x'), b = text('2', 'y')
    expect(freshEvents([a], [a, b])).toEqual([b])
    expect(freshEvents([a, b], [a, b])).toEqual([])
  })

  it('terminal lines are new when the screen shows them more often than last time', () => {
    const first = freshLines(undefined, 'Wrote a.html\nspinner')
    expect(first.fresh).toEqual(['Wrote a.html'])
    expect(freshLines(first.counts, '  Wrote a.html  \nspinner 2').fresh).toEqual([])
    expect(freshLines(first.counts, 'Wrote a.html\nWrote a.html').fresh).toEqual(['Wrote a.html'])
    expect(freshLines(undefined, '⏺ Read(a.html)\n  └ Read b.html').fresh).toEqual([])  // looking is not making
  })

  it('the newest page is the one on the lowest new line', () => {
    expect(newestNamed(['a.html', 'docs/b.html'], ['Wrote docs/b.html', 'Wrote a.html'])).toBe('a.html')
    expect(newestNamed(['a.html', 'b.html'], ['a.html and then b.html'])).toBe('b.html')
    expect(newestNamed(['a.html'], [])).toBe('')
  })
})
