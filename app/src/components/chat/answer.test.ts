// 2026-12-01: picking an answer in the chat took 2 to 4 s to show (the question stayed until the next look at Claude's
// screen, or the one after, when a look begun before the press brought the old screen back), so it got pressed again
// and "111" landed in Claude's box.
import { describe, expect, it, vi } from 'vitest'

import { en } from '../../i18n'
import hook from './useChat.ts?raw'
import view from './ChatView.tsx?raw'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))

describe('picking an answer', () => {
  it('shows the pick at once, with no buttons to press again', () => {
    expect(view).toContain('onClick={() => pick(o)}')
    expect(view).toContain("t('terminals.chat.view.sent', { answer: answered.label })")
    expect(en.terminals.chat.view.sent).toBe('Sent: {answer}')
    expect(view).toMatch(/answered\?\.id === askId \? \(/)
    expect(view).toContain('ANSWER_SHOWS_MS')  // a pick Claude never took: the buttons come back
  })

  it('makes the chat look again at once, then often, and never shows a screen from before the press', () => {
    expect(hook).toContain("pressed(tab.key, () => call('chat.key'")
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
