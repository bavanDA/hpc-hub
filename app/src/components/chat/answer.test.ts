// 2026-12-01: picking an answer in the chat took 2 to 4 s to show (the question stayed until the next look at Claude's
// screen, or the one after, when a look begun before the press brought the old screen back), so it got pressed again
// and "111" landed in Claude's box.
import { describe, expect, it, vi } from 'vitest'

import { en } from '../../i18n'
import card from './AskAnswers.tsx?raw'
import hook from './useChat.ts?raw'
import view from './ChatView.tsx?raw'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))

describe('picking an answer', () => {
  it('shows the pick at once, with no buttons to press again', () => {
    expect(card).toContain('onClick={() => pick(o)}')
    expect(card).toContain("t('terminals.chat.view.sent', { answer: answered.label })")
    expect(en.terminals.chat.view.sent).toBe('Sent: {answer}')
    expect(card).toContain('if (answered) return (')
    expect(view).toContain('<div key={askId}')  // the next question: a card of its own, with its buttons
  })

  // on a slow link the buttons came back 6 s after the press, before it had even landed, and a second press
  // answered the next question
  it('gives the buttons back only when the pick landed and a later look still shows the question', async () => {
    const { backAgain } = await import('./AskAnswers')
    expect(backAgain(0, Date.now())).toBe(false)  // still on its way
    expect(backAgain(10_000, 9_000)).toBe(false)  // the last look began before it landed
    expect(backAgain(10_000, 11_000)).toBe(false)  // the agent may still be drawing
    expect(backAgain(10_000, 13_000)).toBe(true)
  })

  it('makes the chat look again at once, then often, and never shows a screen from before the press', () => {
    expect(hook).toContain("call<Pressed>('chat.key'")
    expect(hook).toContain('const stale = began < (acted.get(tab.key) ?? 0)')
    expect(hook).toContain('stale ? now.screen : sameScreen(now.screen, screen)')
    expect(hook).toMatch(/SOON_MS = \d+/)
  })

  it('pressed hands back what the press answered, even when it fails', async () => {
    const { pressed } = await import('./useChat')
    await expect(pressed('wulver/tmux-1', async () => ({ pressed: true }))).resolves.toEqual({ pressed: true })
    await expect(pressed('wulver/tmux-1', async () => { throw new Error('Connect first') })).rejects.toThrow('Connect first')
  })
})
