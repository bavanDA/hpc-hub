import { describe, expect, it } from 'vitest'

import real from './fixtures/stop-and-rewind.json'
import { items, type ReadAnswer, type Screen } from './model'
import { empty, merge, older, sameScreen } from './state'
import { en } from '../../i18n'
import view from './ChatView.tsx?raw'

const F = '~/.claude/projects/-home-jdoe-proj/3f2a9c1e.jsonl'

describe('reads add up', () => {
  it('the first read, then only what is new, each event once', () => {
    let s = merge(empty(), { file: F, offset: 100, trimmed: true, cwd: '/home/jdoe/proj',
      events: [{ kind: 'user', id: 'u1', text: 'hi' }] })
    expect([s.waiting, s.trimmed, s.offset, s.cwd]).toEqual([false, true, 100, '/home/jdoe/proj'])
    s = merge(s, { file: F, offset: 180, trimmed: false, events: [{ kind: 'user', id: 'u1', text: 'hi' },
      { kind: 'text', id: 'a1', text: 'hello' }] })
    expect(s.events.map((e) => e.id)).toEqual(['u1', 'a1'])
    expect(s.trimmed).toBe(true)  // still: the start was never read
  })

  it('a scroll to the top puts what came before in front, down to the file\'s start', () => {
    // 2026-12-15: "if the user scrolls up, it should fetch the previous chats"
    let s = merge(empty(), { file: F, offset: 900, start: 500, trimmed: true, events: [{ kind: 'user', id: 'u2', text: 'more' }] })
    expect(s.start).toBe(500)
    s = merge(s, { file: F, offset: 950, start: 900, events: [{ kind: 'text', id: 'a2', text: 'ok' }] })
    expect(s.start).toBe(500)  // a later read begins where the last stopped: not the earliest line held
    s = older(s, { start: 100, trimmed: true, events: [{ kind: 'user', id: 'u1', text: 'hi' }, { kind: 'user', id: 'u2', text: 'more' }],
      links: [['u2', 'u1']] }, { file: F, before: 500 })
    expect(s.events.map((e) => e.id)).toEqual(['u1', 'u2', 'a2'])  // in front, each event once
    expect([s.start, s.trimmed, s.older, s.links.u2]).toEqual([100, true, ['u1'], 'u1'])
    s = older(s, { start: 0, trimmed: false, events: [{ kind: 'text', id: 'a0', text: 'first' }], links: [] }, { file: F, before: 100 })
    expect([s.events[0].id, s.start, s.trimmed]).toEqual(['a0', 0, false])
    const stuck = older(s, { start: 100, trimmed: true, events: [], links: [] }, { file: F, before: 0 })  // nothing, and no further: asks no more
    expect([stuck.start, stuck.trimmed]).toEqual([0, true])
  })

  it('a chat begun by /clear comes after what the view holds; one taken up again takes its place', () => {
    const G = F.replace('3f2a9c1e', '9b9b9b9b')
    const held = { ...merge(empty(), { file: F, offset: 100, events: [{ kind: 'user', id: 'u1', text: 'hi' }] }), since: 5 }
    const cleared = merge(held, { file: G, offset: 10, start: 0, events: [{ kind: 'user', id: 'u2', text: 'new' }] })
    expect(cleared.events.map((e) => e.kind + (e.kind === 'user' ? e.text : ''))).toEqual(['userhi', 'note', 'usernew'])
    expect(cleared.since).toBe(0)  // found: it is looked for no longer
    const back = merge(cleared, { file: F, offset: 900, start: 700, trimmed: true, reset: true,
      events: [{ kind: 'user', id: 'u1', text: 'hi' }] })
    expect(back.events.map((e) => e.id)).toEqual(['u1'])
    expect([back.start, back.trimmed, back.offset]).toEqual([700, true, 900])
  })

  it('a read back that lands after the chat moved on (a /clear, a file started over, a newer read back) is dropped', () => {
    // the read back takes seconds over ssh; meanwhile the view may hold another file, whose events it must not get
    const s = merge(empty(), { file: F, offset: 1000, start: 500, trimmed: true, events: [{ kind: 'text', id: 'a2', text: 'ok' }] })
    const back = { start: 100, trimmed: true, events: [{ kind: 'user' as const, id: 'u1', text: 'hi' }], links: [] }
    const asked = { file: F, before: 500 }
    const cleared = merge(s, { file: F.replace('3f2a', '9b9b'), offset: 5, start: 0, events: [{ kind: 'user', id: 'u9', text: 'again' }] })
    expect(older(cleared, back, asked)).toBe(cleared)
    const over = merge(s, { file: F, offset: 3, start: 0, reset: true, events: [{ kind: 'user', id: 'u2', text: 'new' }] })
    expect(older(over, back, asked)).toBe(over)
    const further = older(s, back, asked)  // read back once already: an answer for the old start is stale
    expect(older(further, { ...back, start: 40, events: [{ kind: 'user', id: 'u0', text: 'first' }] }, asked)).toBe(further)
    expect(further.events.map((e) => e.id)).toEqual(['u1', 'a2'])
  })

  it('after /clear the new file follows a note', () => {
    let s = merge(empty(), { file: F, offset: 10, events: [{ kind: 'user', id: 'u1', text: 'hi' }] })
    s = merge(s, { file: F.replace('3f2a', '9b9b'), offset: 5, events: [{ kind: 'user', id: 'u9', text: 'again' }] })
    expect(s.events.map((e) => e.kind === 'note' ? 'note' : e.id)).toEqual(['u1', 'note', 'u9'])
  })

  it('a file that started over starts the view over', () => {
    let s = merge(empty(), { file: F, offset: 10, events: [{ kind: 'user', id: 'u1', text: 'hi' }] })
    s = merge(s, { file: F, offset: 3, reset: true, events: [{ kind: 'user', id: 'u2', text: 'new' }] })
    expect(s.events.map((e) => e.id)).toEqual(['u2'])
  })

  it('a chat HPC Hub cannot follow says so; one it already showed keeps showing', () => {
    expect(merge(empty(), { waiting: true, unknown: true }).unknown).toBe(true)
    const shown = merge(empty(), { file: F, offset: 10, events: [] })
    expect(merge(shown, { waiting: true }).waiting).toBe(false)
  })
})

// From a real Claude Code (2026-11-22, made-up paths): a message stopped before Claude answered, then sent again
// (Claude gave it back and the next message ran into it), a rewind to "Also: what is 2+2?" (Esc Esc) and a new
// message from there, and at the end a message Claude gave back, still in its box.
const read = real as unknown as Required<Pick<ReadAnswer, 'events' | 'links'>>
const said = (s: ReturnType<typeof merge>, draft = '') =>
  items(s.events, '', draft, s.links).flatMap((i) => i.kind === 'note' ? [`(${i.text})`]
    : i.kind === 'user' ? [i.again ? `again: ${i.text}` : i.text] : [])

describe('stopping, editing and going back (2026-11-22 report)', () => {
  it('nothing you sent is ever left out, also what a rewind went back on', () => {
    const shown = said(merge(empty(), { file: F, offset: 9000, ...read }))
    for (const t of ['Also: what is 2+2?', 'Write a 400 word story about a fox.', 'Make it funny please.',
      'Also: what is 2+2?What is 3+3?']) expect(shown).toContain(t)
    expect(shown.filter((t) => t.includes('Count slowly'))).toHaveLength(2)
  })

  it('a message stopped before Claude answered and sent again says so', () => {
    const shown = said(merge(empty(), { file: F, offset: 9000, ...read }))
    expect(shown[0]).toMatch(/^again: Count slowly/)
    expect(shown[1]).toMatch(/^Count slowly .*sentence\.Just say hello\.$/)
    expect(shown.filter((t) => t.startsWith('again:'))).toHaveLength(1)  // the rewind's had an answer between
  })

  it('the same when the file comes in several reads', () => {
    const half = Math.floor(read.links.length / 2)
    const cut = read.events.findIndex((e) => e.line === read.links[half][0])
    let s = merge(empty(), { file: F, offset: 10, events: read.events.slice(0, cut), links: read.links.slice(0, half) })
    s = merge(s, { file: F, offset: 9000, events: read.events.slice(cut), links: read.links.slice(half) })
    expect(said(s)).toEqual(said(merge(empty(), { file: F, offset: 9000, ...read })))
  })

  it('without links (an older backend) nothing is marked', () => {
    expect(said(merge(empty(), { file: F, offset: 9000, events: read.events })).some((t) => t.startsWith('again:'))).toBe(false)
  })

  it('a message Claude gave back, still in its box, is not shown as sent', () => {
    const s = merge(empty(), { file: F, offset: 9000, ...read })
    const draft = 'Write a long poem about snow.\nMake every stanza rhyme.'
    expect(said(s).at(-1)).toBe(draft)
    expect(said(s, draft)).not.toContain(draft)
    expect(said(s, 'something else').at(-1)).toBe(draft)  // only that very message
  })

  it("Claude's interrupted line reads as a note", () => {
    expect(said(merge(empty(), { file: F, offset: 9000, ...read }))).toContain('(Stopped)')
  })

  it('two messages with an answer between are never marked, even from the same line', () => {
    const ev = [{ kind: 'user' as const, id: 'u1', text: 'a', line: 'u1' }, { kind: 'text' as const, id: 't', text: 'ok', line: 't' },
      { kind: 'user' as const, id: 'u2', text: 'b', line: 'u2' }]
    expect(items(ev, '', '', { u1: 's1', t: 'u1', u2: 's1' }).some((i) => i.kind === 'user' && i.again)).toBe(false)
  })
})

describe('a look that found nothing new', () => {  // 2026-12-21: a long chat was worked out again every 1.5 s, idle or not
  const first = merge(empty(), { file: 'a', offset: 10, start: 0, now: { model: 'claude-opus-5-6', effort: 'high' },
    events: [{ kind: 'user', id: 'u', text: 'hi' }], links: [['u', '']] })
  it('leaves the state as it is, so nothing is drawn again', () => {
    expect(merge(first, { file: 'a', offset: 10, start: 10, cwd: '', events: [], links: [], now: {} })).toBe(first)
  })
  it('keeps the events and links when only the place in the file moved on', () => {
    const next = merge(first, { file: 'a', offset: 20, start: 10, events: [], links: [] })
    expect(next.offset).toBe(20)
    expect(next.events).toBe(first.events)
    expect(next.links).toBe(first.links)
  })
  it('clears an error, and waiting, all the same', () => {
    const r = { file: 'a', offset: 10, events: [], links: [] }
    expect(merge({ ...first, error: 'timed out' }, r).error).toBe('')
    expect(merge(empty(), { waiting: true }).waiting).toBe(true)
  })
  it('keeps the same screen object while the screen says the same', () => {
    const was: Screen = { busy: false, mode: 'auto', ask: null, agents: [] }
    expect(sameScreen(was, { ...was, agents: [] })).toBe(was)
    expect(sameScreen(was, { ...was, busy: true })).toEqual({ ...was, busy: true })
  })
})

describe('a tab whose screen shows another chat than the one read', () => {
  const read = { file: 'a.jsonl', offset: 9, events: [], links: [] }
  it('is said while it is so, and no longer', () => {
    const held = merge(empty(), read)
    expect(held.apart).toBe('')
    const apart = merge(held, { ...read, apart: 'unsure' })
    expect(apart.apart).toBe('unsure')
    expect(merge(apart, { ...read, apart: 'unsure' })).toBe(apart)
    expect(merge(apart, { ...read, file: 'b.jsonl' }).apart).toBe('')
  })
  it('has words for both, and the terminal is named where it helps', () => {
    expect(view).toMatch(/state\.apart && [\s\S]{0,300}apartNew[\s\S]{0,60}apartUnsure/)
    expect(en.terminals.chat.view.apartNew).toContain('new chat')
    expect(en.terminals.chat.view.apartUnsure).toContain('terminal')
  })
})
