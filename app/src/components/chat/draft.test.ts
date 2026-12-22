// 2026-11-23 report: a long message typed in the chat was gone after going to another page or tab (or picking a
// command from the / menu). What you type is kept per tab until you send it.
import { beforeEach, describe, expect, it } from 'vitest'

import view from './ChatView.tsx?raw'
import run from '../terminals/workspace/run.ts?raw'
import tabs from '../terminals/tabs.ts?raw'
import { change, held, landed, newId } from './held'
import { clearDrafts, DRAFT_MAX, ECHO_MS, isEcho, loadDraft, moveDraft, saveDraft } from './draft'

const store = new Map<string, string>()
beforeEach(() => {
  store.clear()
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v) },
      removeItem: (k: string) => { store.delete(k) },
      get length() { return store.size },
      key: (i: number) => [...store.keys()][i] ?? null,
    },
  })
})
const tab = { cluster: 'wulver', session: 'hpchub-claude-1659999-ab12cd34' }

describe('the text you typed', () => {
  it('comes back for the same tab', () => {
    const long = 'Please rewrite the analysis section.\n'.repeat(80)
    saveDraft(tab, long)
    expect(loadDraft(tab)).toBe(long)
    expect(loadDraft({ ...tab })).toBe(long)  // a new view of the same session (another page and back, a reload)
  })
  it('is kept per tab and per cluster', () => {
    saveDraft(tab, 'for this one')
    expect(loadDraft({ ...tab, session: 'hpchub-claude-1659999-ef56ab78' })).toBe('')
    expect(loadDraft({ ...tab, cluster: 'delta' })).toBe('')
  })
  it('goes once sent (an empty box forgets it)', () => {
    saveDraft(tab, 'hello')
    saveDraft(tab, '')
    expect(loadDraft(tab)).toBe('')
    saveDraft(tab, '   \n')
    expect(store.size).toBe(0)
  })
  it('is capped', () => {
    saveDraft(tab, 'x'.repeat(DRAFT_MAX + 50))
    expect(loadDraft(tab).length).toBe(DRAFT_MAX)
  })
  it('without storage nothing breaks', () => {
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, get: () => { throw new Error('off') } })
    expect(() => saveDraft(tab, 'hi')).not.toThrow()
    expect(loadDraft(tab)).toBe('')
  })
})

describe('Clear chat previews and drafts (Settings)', () => {
  it('forgets every unsent draft and nothing else in the window storage', () => {
    saveDraft(tab, 'half a message')
    saveDraft({ cluster: 'delta', session: 'hpchub-claude-1700000-cd34ef56' }, 'another one')
    const others = { 'hpchub-appearance': 'dark', 'hpchub-chat-view': 'terminal', 'hpc-hub.settings.page': 'advanced',
      'hpchub.renameChat': 'off' }
    for (const [k, v] of Object.entries(others)) store.set(k, v)
    expect(clearDrafts()).toBe(2)
    expect(loadDraft(tab)).toBe('')
    expect(Object.fromEntries(store)).toEqual(others)
    expect(clearDrafts()).toBe(0)
  })
  it('empties the box of a chat open at the time', async () => {
    expect(view).toContain('window.addEventListener(DRAFTS_CLEARED, cleared)')
    const prefs = (await import('../app/Preferences.tsx?raw')).default
    expect(prefs).toContain('window.dispatchEvent(new Event(DRAFTS_CLEARED))')
    expect(prefs).toContain("call('app.clear_chats')")
    expect(prefs).toMatch(/inner === 'clearChats' && <ConfirmDialog/)  // asks first
  })
})

describe('a chat that comes back under a new name', () => {
  // PR 9 review: with the storage full the move failed quietly, and the old copy, the only one, was deleted after it
  it('keeps the old copy when the new one could not be written', () => {
    saveDraft(tab, 'a long message')
    localStorage.setItem = () => { throw new Error('QuotaExceededError') }
    moveDraft(tab.cluster, tab.session, 'hpchub-claude-1660000-ab12cd34')
    expect(loadDraft(tab)).toBe('a long message')
  })
})

describe('the chat view keeps it', () => {
  it('starts from the kept text and keeps every change', () => {
    const typed = { cluster: 'wulver', session: 'hpchub-claude-4-dddddddd' }
    saveDraft(typed, 'half a mess')
    expect(held(typed).text).toBe('half a mess')
    change(typed, 'text', 'half a message')
    expect(loadDraft(typed)).toBe('half a message')
    expect(view).toContain("const setDraft = (to: string | ((was: string) => string)) => change(tab, 'text', to)")
  })
  it('a command from the / menu never wipes what you typed', () => {
    expect(view).toContain('const mine = text === draft')
    expect(view).toMatch(/if \(mine\) \{.*\n\s+setDraft\(\(d\) => d === text \? '' : d\)\n/)
    expect(view).not.toContain("if (c === '/model' || c === '/effort') setDraft(c + ' ')")
    expect(view).toContain("else if (!draft.trim()) setDraft(c + ' ')")
  })
})

// 2026-11-24 report: "I send the msg but still msg show in chat box". Claude's box showed the message on its way in
// (the paste, before Enter took it); the view took that for a message Claude gave back and put it in the box again.
describe('the message you just sent, still in Claude\'s box for a moment', () => {
  const text = 'I downloaded them, can you rename them\nand update your html'
  const sent = { text, at: 1_000, seen: false }
  it('is not brought back into your box', () => {
    expect(isEcho('I downloaded them, can you rename them and update your html', sent, 2_000)).toBe(true)
    expect(isEcho('I downloaded them, can you', sent, 2_000)).toBe(true)  // part of the paste so far
    expect(isEcho('[Pasted text #1 +12 lines]', sent, 2_000)).toBe(true)  // how Claude shows a long paste
  })
  it('other text in Claude\'s box still comes back', () => {
    expect(isEcho('a message from before', sent, 2_000)).toBe(false)
    expect(isEcho('', sent, 2_000)).toBe(false)
    expect(isEcho(text, null, 2_000)).toBe(false)  // nothing sent from here
  })
  it('long after the send, it is Claude\'s again (Enter never took it)', () => {
    expect(isEcho(text, sent, 1_000 + ECHO_MS + 1)).toBe(false)
  })
  it('the view hides it everywhere, and Stop or an emptied box ends it', () => {
    expect(view).toContain('const given = echo ? \'\' : inBox')
    expect(view).toContain('sent.current = { text: msg, at: Date.now(), seen: false }')
    expect(view).toContain('if (sent.current?.seen) sent.current = null')
    expect(view).toContain('onClick={() => { sent.current = null; stop().catch(fail) }}')
  })
})

// 2026-12-06 report: a message Claude never took was lost when the ended chat was opened again (a new session name)
describe('a chat that comes back under a new session name', () => {
  const next = 'hpchub-claude-1748302-35402a89'
  it('takes along what was in its message box', () => {
    saveDraft(tab, 'look at the screenshots folder')
    moveDraft(tab.cluster, tab.session, next)
    expect(loadDraft({ ...tab, session: next })).toBe('look at the screenshots folder')
    expect(loadDraft(tab)).toBe('')
  })
  it('puts it ahead of what the new one already has', () => {
    saveDraft(tab, 'the old one')
    saveDraft({ ...tab, session: next }, 'typed since')
    moveDraft(tab.cluster, tab.session, next)
    expect(loadDraft({ ...tab, session: next })).toBe('the old one\n\ntyped since')
  })
  it('an empty box, or the same name, changes nothing', () => {
    saveDraft({ ...tab, session: next }, 'typed since')
    moveDraft(tab.cluster, tab.session, next)
    expect(loadDraft({ ...tab, session: next })).toBe('typed since')
    saveDraft(tab, 'stays')
    moveDraft(tab.cluster, tab.session, tab.session)
    expect(loadDraft(tab)).toBe('stays')
  })
  it('is wired where a chat comes back', () => {
    expect(run).toContain('moveDraft(cluster, p.session, c.name)')
    expect(tabs).toContain('moveDraft(cluster, session, c.name)')
    expect(view).toContain('setDraft((d) => unsentInto(d, fresh))')
  })
})

describe('the pictures and files waiting with it', () => {
  const later = { ...tab, session: 'hpchub-claude-1660001-ab12cd34' }
  const put = (session: string) => {
    const at = { cluster: 'wulver', session }, id = newId()
    change(at, 'pics', [{ id, url: 'data:x', path: null }])
    change(at, 'files', [{ id: newId(), name: 'a.pdf', path: '/p/tmp/pasted/a.pdf', percent: 100 }])
    return { at, id }
  }
  it('go along to the new name, also one that lands on the cluster only then', () => {
    const { at, id } = put('hpchub-claude-1-aaaaaaaa')
    moveDraft('wulver', at.session, later.session)
    landed(id, { path: '/h/.hpc-hub/pastes/paste-1.png' })
    expect(held(at)).toMatchObject({ pics: [], files: [] })
    expect(held(later)).toMatchObject({ pics: [{ path: '/h/.hpc-hub/pastes/paste-1.png' }], files: [{ name: 'a.pdf' }] })
  })
  it('are written down once they are on the cluster, for a reload', () => {
    const { id } = put('hpchub-claude-2-bbbbbbbb')
    const kept = () => JSON.parse(store.get('hpchub-chat-attached:wulver/hpchub-claude-2-bbbbbbbb')!)
    expect(kept()).toEqual({ pics: [], files: [{ name: 'a.pdf', path: '/p/tmp/pasted/a.pdf' }] })
    landed(id, { path: '/q.png' })
    expect(kept().pics).toEqual(['/q.png'])
    store.set('hpchub-chat-attached:wulver/s-reloaded', JSON.stringify(kept()))
    expect(held({ cluster: 'wulver', session: 's-reloaded' })).toMatchObject({ pics: [{ path: '/q.png' }], files: [{ name: 'a.pdf' }] })
  })
  it('go with Clear chat previews and drafts; a message on its way stays', () => {
    const { at } = put('hpchub-claude-3-cccccccc')
    change(at, 'pending', [{ id: 'p', text: 'hi', at: 1, before: 0 }])
    clearDrafts()
    expect(held(at)).toMatchObject({ pics: [], files: [], pending: [{ id: 'p' }] })
    expect([...store.keys()].filter((k) => k.includes('attached'))).toEqual([])
  })
})
