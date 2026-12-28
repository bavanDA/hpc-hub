// Find counts matches in the chat's texts, without drawing them: as many as the page marks once a row is drawn.
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { MarkdownView } from '../markdown/MarkdownView'
import { count, counting, markedTexts, mayHold, placeIn, spotAt, type Hits } from './findHits'
import { items, type ChatEvent, type Item } from './model'

vi.mock('../../rpc', () => ({ call: vi.fn(() => new Promise(() => {})), on: () => () => {} }))
vi.mock('../app/platform', () => ({ inTauri: false, isMac: false }))

const reply = (text: string): Item => ({ kind: 'text', id: 't', text })
const drawn = (text: string, find: string) =>
  (renderToStaticMarkup(createElement(MarkdownView, { text, look: 'chat', find, onSpot: () => {} })).match(/<mark/g) ?? []).length
const counted = (it: Item, q: string) => count(markedTexts(it).join('\0').toLowerCase(), q)

describe('a reply', () => {
  const REPLIES = [
    'The **mem**ory of `memory.py` is in memory, see [memory](https://example.edu/memory).',
    '| run | memory |\n|---|---|\n| memory | 3 GB |\n\n- [x] memory\n- memo\\_ry and mem&#111;ry',
    '```python\nmemory = 1  # Memory\n```\n\nSo $memory_k$ and\n\n$$memory$$\n\n\\(memory\\)',
    'src/memory.py:12 and /home/u/memory/x.txt <b>memory</b> <!-- memory -->',
    '# Memory\n\n> memory\n\n![memory](memory.png) ~~memory~~ memory[^1]\n\n[^1]: memory',
  ]
  it.each(REPLIES)('counts what the page marks: %s', (text) => {
    for (const q of ['memory', 'Mem', 'm', '**', 'memo_ry', '3 gb', 'x']) expect([q, counted(reply(text), q)]).toEqual([q, drawn(text, q)])
  })
  it.each(REPLIES)('is drawn again only for a word it may hold: %s', (text) => {
    for (const q of ['memory', 'memo_ry', 'ry of', 'zebra']) if (drawn(text, q)) expect(mayHold(text, q)).toBe(true)
    expect(mayHold('plain words', 'zebra')).toBe(false)
    expect(mayHold('plain words', '')).toBe(false)
  })
})

describe('the other rows', () => {
  const chat: ChatEvent[] = [
    { kind: 'user', id: 'u', text: 'Is the memory enough?' },
    { kind: 'tool', id: 'b', name: 'Bash', input: { command: 'grep memory x', description: 'Look for memory' } },
    { kind: 'result', id: 'r', tool: 'b', text: 'memory\nmemory', error: false },
    { kind: 'tool', id: 'e', name: 'Edit', input: { file_path: 'memory.py', old_string: 'memory = 1', new_string: 'memory = 2' } },
    { kind: 'note', id: 'n', text: 'memory' },
    { kind: 'note', id: 'h', text: 'A hook about memory\nmemory', hook: 'other' },
    { kind: 'tool', id: 'd', name: 'TodoWrite', input: { todos: [{ content: 'memory', status: 'pending' }] } },
  ]
  it('count your words, a card with its folded part, and notes; not what is never marked', () => {
    expect(items(chat).map((x) => [x.id, counted(x, 'memory')])).toEqual([['u', 1], ['b', 4], ['e', 3], ['n', 1], ['h', 1], ['d', 0]])
  })
  it('are counted in turns, each text read once', () => {
    const known = new Map(), all = items(chat)
    const next = counting(all, 'memory', known)
    expect(next(() => true)).toMatchObject({ total: 1, done: false })
    expect(next(() => false)).toMatchObject({ total: 10, done: true })
    const first = known.get('b')
    counting(items(chat), 'mem', known)(() => false)
    expect(known.get('b')).toBe(first)
  })
})

describe('the match you are on', () => {
  const hits: Hits = { query: 'm', rows: [{ id: 'a', n: 2 }, { id: 'b', n: 3 }], total: 5, done: true }
  it('is a place in a row, and its number among them all', () => {
    expect([0, 1, 2, 4, 5].map((n) => spotAt(hits, n))).toEqual([{ id: 'a', k: 0 }, { id: 'a', k: 1 }, { id: 'b', k: 0 }, { id: 'b', k: 2 }, null])
    expect(placeIn(hits, { id: 'b', k: 1 })).toBe(3)
    for (const gone of [null, { id: 'b', k: 3 }, { id: 'c', k: 0 }]) expect(placeIn(hits, gone)).toBe(-1)
  })
})
