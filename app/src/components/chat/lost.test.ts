import { describe, expect, it } from 'vitest'

import { en } from '../../i18n'
import { starting, type Screen } from './model'
import view from './ChatView.tsx?raw'

describe('an input box that can\'t be told on the screen', () => {
  it('takes no keys, and the chat says where to look instead of "starting"', () => {
    expect(starting({ busy: false, mode: 'ask', ask: null, ready: false, box: false, lost: true } as Screen)).toBe(true)
    expect(view).toMatch(/wait && \(screen\?\.lost \? [\s\S]{0,400}view\.lost[\s\S]{0,300}onClick=\{onTerminal\}/)
    expect(en.terminals.chat.view.lost).toContain('Look in the terminal')
  })
})
