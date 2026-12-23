// 2026-11-24 report: "when I send msg in claude chat, it doesn't look real". Your message showed only once Claude
// wrote it to its file, seconds later; now a dimmed copy shows at once and goes when Claude's file has it.
import { describe, expect, it } from 'vitest'

import type { Item } from './model'
import { backInto, QUEUED_MS, type Pending, pend, pendingNote, pends, settle, unsentInto, without, wouldShow } from './pending'

const user = (id: string, text: string): Item => ({ kind: 'user', id, text })
const reply = (id: string, text: string): Item => ({ kind: 'text', id, text })

describe('a message that was refused', () => {
  it('comes back to the box, with what you began to write since and another that was refused', () => {
    expect(backInto('', 'the first')).toBe('the first')
    expect(backInto(backInto('', 'the first'), 'the second')).toBe('the first\n\nthe second')
    expect(backInto('and then', 'the first')).toBe('and then\n\nthe first')
    expect(backInto('the first', 'the first')).toBe('the first')
  })
})

describe('a message you send', () => {
  it('shows at once, unless it is a / command or a ! shell line', () => {
    expect(pends('can you rerun the job on wulver?')).toBe(true)
    expect(pends('/home/me/x.py fails, why?')).toBe(true)
    expect(pends('/compact')).toBe(false)
    expect(pends('  /model opus')).toBe(false)
    expect(pends('! squeue -u jdoe')).toBe(false)
    expect(pends('   \n')).toBe(false)
  })

  it('goes once Claude\'s file has it (spaces and lines as Claude wrote them)', () => {
    const p = pend('rename them\nand update  the html', [], [], 1_000, 'p1')
    expect(settle([p], [], '')).toEqual({ left: [p], took: [] })
    const now = [user('u1', 'rename them and update the html')]
    expect(settle([p], now, '')).toEqual({ left: [], took: ['u1'] })
  })

  it('goes also when the file\'s copy of a long one was cut', () => {
    const long = Array.from({ length: 900 }, (_, i) => `line ${i} of a log`).join('\n')
    const p = pend(long, [], [], 1_000, 'p1')
    const cut = (text: string, at = 12_000) => `${text.slice(0, at)}\n[${text.length - at} more characters]`
    expect(settle([p], [user('u1', cut(long))], '')).toEqual({ left: [], took: ['u1'] })
    expect(settle([p], [user('u1', cut(`x${long}`))], '').left).toEqual([p])  // another long one
    expect(settle([p], [user('u1', long.slice(0, 12_000))], '').left).toEqual([p])
  })

  it('the same text sent before is not this one: it waits for one more', () => {
    const before = [user('u1', 'yes'), reply('t1', 'Done.')]
    const p = pend('yes', before, [], 1_000, 'p1')
    expect(settle([p], before, '').left).toEqual([p])
    expect(settle([p], [...before, user('u2', 'yes')], '').took).toEqual(['u2'])
  })

  it('two the same, one after the other, wait for two', () => {
    const a = pend('go on', [], [], 1_000, 'p1')
    const b = pend('go on', [], [a], 1_100, 'p2')
    const one = [user('u1', 'go on')]
    expect(settle([a, b], one, '')).toEqual({ left: [b], took: ['u1'] })
    const [then] = without([a, b], one, '')
    expect(settle([then], one, '').left).toEqual([then])
    expect(settle([then], [...one, user('u2', 'go on')], '')).toEqual({ left: [], took: ['u2'] })
    // the first already in Claude's file when the second is sent: the second waits for the next one only
    const c = pend('go on', one, [a], 3_000, 'p3')
    expect(settle([a, c], one, '').left).toEqual([c])
    expect(settle([c], [...one, user('u2', 'go on')], '').took).toEqual(['u2'])
  })

  it('only messages of yours count, not Claude saying the same', () => {
    const p = pend('ok', [], [], 1_000, 'p1')
    expect(settle([p], [reply('t1', 'ok'), { kind: 'command', id: 'c1', text: 'ok' }], '').left).toEqual([p])
  })

  it('goes when Claude got it with a few characters that were in its box in front', () => {
    // 2026-12-13 report: "ثا" from a Persian keyboard sat in Claude's box; the dimmed copy stayed, Sending…
    const before = [user('u0', 'earlier'), reply('t0', 'Done.')]
    const p = pend('I need them to study', before, [], 1_000, 'p1')
    expect(settle([p], [...before, user('u1', 'ثاI need them to study')], '')).toEqual({ left: [], took: ['u1'] })
    expect(settle([p], [...before, user('u1', '۵ I need them  to\nstudy')], '').left).toEqual([])
  })

  it('not for a message of yours from before it, a longer one, or one that only ends the same', () => {
    const p = pend('yes', [user('u0', 'ok yes')], [], 1_000, 'p1')
    expect(settle([p], [user('u0', 'ok yes')], '').left).toEqual([p])  // already there when you sent it
    const q = pend('run it', [], [], 1_000, 'p2')
    expect(settle([q], [user('u1', 'please do not ever run it')], '').left).toEqual([q])  // too much in front
    expect(settle([q], [reply('t1', 'ok run it')], '').left).toEqual([q])  // Claude's words, not yours
  })

  it('one message with stray characters takes the place of one copy only', () => {
    const a = pend('go on', [], [], 1_000, 'p1')
    const b = pend('go on', [], [a], 1_100, 'p2')
    expect(settle([a, b], [user('u1', 'xgo on')], '')).toEqual({ left: [b], took: ['u1'] })
  })

  it('a word before a short one is a message of its own', () => {
    const p = pend('yes', [user('u0', 'earlier')], [], 1_000, 'p1')
    expect(settle([p], [user('u0', 'earlier'), user('u1', 'oh yes')], '').left).toEqual([p])
  })

  it('one of which it is not known where it was sent is not taken for another', () => {
    const old = { id: 'p1', text: 'go on', at: 1_000 }
    expect(settle([old], [user('u1', 'go on')], '').left).toEqual([old])
  })

  describe('belongs to the chat it was sent in', () => {
    const chat = (file: string, events: Item[], start = 0, offset = 100) => ({ file, start, offset, events })
    const first = [user('u1', 'go on'), reply('t1', 'Done.')]
    const p = pend('go on', first, [], 1_000, 'p1', chat('a', first))
    const last = [reply('t7', 'And so on.'), user('u8', 'go on')]

    it('another chat that has the same words did not take it, nor can it say that it was not sent', () => {
      const other = [user('v1', 'go on'), user('v2', 'go on')]
      expect(settle([p], other, '', chat('b', other)).left).toEqual([p])
      expect(wouldShow(p, other, chat('b', other))).toBe(false)
      expect(wouldShow(p, first, chat('a', first))).toBe(true)
    })
    it('one that goes on behind it in the same view did', () => {
      const both = [...first, user('v1', 'go on')]
      expect(settle([p], both, '', chat('b', both)).took).toEqual(['v1'])
    })
    it('a view that holds only what came after it knows too; one that has not read that far does not', () => {
      expect(settle([p], last, '', chat('a', last, 100, 200)).took).toEqual(['u8'])
      expect(settle([p], last, '', chat('a', last, 0, 80)).left).toEqual([p])
      expect(wouldShow(p, last, chat('a', last, 0, 80))).toBe(false)
    })
    it('one that began the chat is its first message, and the next one comes behind it', () => {
      const none = chat('', [], 0, -1)
      const a = pend('go on', [], [], 1_000, 'p1', none), b = pend('and on', [], [a], 1_100, 'p2', none)
      expect(wouldShow(a, [], none)).toBe(true)
      const begun = [user('u1', 'go on')]
      const left = without([a, b], begun, '', chat('a', begun))
      expect(left.map((x) => x.id)).toEqual(['p2'])
      expect(wouldShow(left[0], begun, chat('a', begun))).toBe(true)
      const old = [user('v1', 'hello'), user('v2', 'go on'), user('v3', 'and on')]
      expect(settle([a, b], old, '', chat('b', old)).left).toEqual([a, b])
      expect(wouldShow(a, old, chat('b', old))).toBe(false)
    })
  })

  it('sent again after nobody knew: the new one is taken first', () => {
    const old: Pending = { ...pend('go on', [], [], 1_000, 'p1'), after: 't0', fate: 'unsure' }
    const before = [reply('t0', 'Done.')]
    const again = pend('go on', before, [old], 9_000, 'p2')
    expect(settle([old, again], [...before, user('u1', 'go on')], '')).toEqual({ left: [old], took: ['u1'] })
  })

  // as a real Codex 0.172 wrote them: stopped with several messages waiting, it takes them as one, a row each
  const waiting = (texts: string[], before: Item[] = []) => texts.reduce<Pending[]>(
    (ps, text, i) => [...ps, pend(text, before, ps, 1_000 + i, `p${i + 1}`)], [])

  it('several that waited go once they came in as one message', () => {
    const before = [user('u1', 'slow work please')]
    const two = waiting(['run the tests again', 'then write the summary'], before)
    const both = user('u2', 'run the tests again\nthen write the summary')
    expect(settle(two, [...before, both], '')).toEqual({ left: [], took: ['u2'] })
    const three = waiting(['yes', 'two rows\nin this one', 'yes'], before)
    expect(settle(three, [...before, user('u2', 'yes\ntwo rows\nin this one\nyes')], '')).toEqual({ left: [], took: ['u2'] })
  })

  it('one sent after them still waits, and the same words later are a new message', () => {
    const ps = waiting(['run it', 'and tell me', 'thanks'])
    const joined = [user('u1', 'run it\nand tell me')]
    expect(settle(ps, joined, '')).toEqual({ left: [ps[2]], took: ['u1'] })
    const again = pend('run it', joined, [], 3_000, 'p9')
    expect(settle([again], joined, '').left).toEqual([again])
  })

  it('short ones too: the first is not taken for stray characters ahead of the last', () => {
    const ps = waiting(['yes', 'go on'])
    expect(settle(ps, [user('u1', 'yes\ngo on')], '')).toEqual({ left: [], took: ['u1'] })
  })

  it('not for a message that holds more than they do, only one of them, or is from before', () => {
    const ps = waiting(['run the first one', 'go on with the others'])
    for (const text of ['run the first one\ngo on with the others\nbut slowly', 'before you do that\nrun the first one\ngo on with the others',
      'go on with the others\nrun the first one', 'run the first one go on with the others', 'run the first one\nand no more']) {
      expect(settle(ps, [user('u1', text)], '').left).toEqual(ps)
    }
    const old = [user('u1', 'run the first one\ngo on with the others')]
    const later = waiting(['run the first one', 'go on with the others'], old)
    expect(settle(later, old, '').left).toEqual(later)
  })

  it('goes when Claude gives it back unsent, never by itself', () => {
    const p = pend('check the logs', [], [], 1_000, 'p1')
    expect(settle([p], [], 'check   the logs').left).toEqual([])
    expect(settle([p], [], 'something else').left).toEqual([p])
    expect(settle([p], [], '').left).toEqual([p])
  })

  it('says Sending…, and Waiting for Claude… a few seconds on while Claude works', () => {
    const p = pend('hi', [], [], 1_000, 'p1')
    expect(pendingNote(p, false, 1_500)).toBe('Sending…')
    expect(pendingNote(p, true, 1_500)).toBe('Sending…')
    expect(pendingNote(p, true, 1_000 + QUEUED_MS)).toBe('Waiting for Claude…')
    expect(pendingNote(p, false, 1_000 + QUEUED_MS)).toBe('Sending…')
  })
  // 2026-12-06 report: a message sent while Claude worked said "Waiting for Claude…" on a chat that had ended
  it('says that it is looked up once the chat is over, and then what became of it', () => {
    const p = pend('look at the screenshots folder', [], [], 1_000, 'p1')
    const says = (fate?: Pending['fate']) => pendingNote({ ...p, fate }, true, 1_000 + QUEUED_MS, 'Claude', true)
    expect(says()).toBe('Checking whether Claude took it…')
    expect(says('checking')).toBe('Checking whether Claude took it…')
    expect(says('notSent')).toBe('Not sent: the chat ended before Claude took it. It is back in the message box.')
    expect(says('unsure')).toBe("HPC Hub can't tell whether Claude took this. Look in the chat before you send it again.")
  })
})

describe('messages the agent never took, once the chat is over', () => {
  const a = pend('look at the screenshots folder', [], [], 1_000, 'p1')
  const b = pend('and fix the paste', [], [a], 2_000, 'p2')
  it('go back into an empty box, in the order you sent them', () => {
    expect(unsentInto('', [a, b])).toBe('look at the screenshots folder\n\nand fix the paste')
  })
  it('go after what you were typing', () => {
    expect(unsentInto('one more thing: ', [a])).toBe('one more thing:\n\nlook at the screenshots folder')
  })
  it('go in once, however often the view looks', () => {
    const once = unsentInto('', [a, b])
    expect(unsentInto(once, [a, b])).toBe(once)
    expect(unsentInto('look  at the\nscreenshots folder', [a])).toBe('look  at the\nscreenshots folder')
  })
  // PR 9 review: any text inside another counted as already there, so a message was dropped
  it('one that is only words inside another is not taken for it', () => {
    const c = pend('Do not deploy yet', [], [], 1_000, 'p3')
    const d = pend('deploy', [], [c], 2_000, 'p4')
    expect(unsentInto('', [c, d])).toBe('Do not deploy yet\n\ndeploy')
    expect(unsentInto('when can we deploy?', [d])).toBe('when can we deploy?\n\ndeploy')
  })
  it('nothing waiting leaves the box as it is', () => {
    expect(unsentInto('typing', [])).toBe('typing')
  })
})
