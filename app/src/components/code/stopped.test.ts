import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'

import { Result } from './Result'

const ask = vi.hoisted(() => ({ status: { id: 'a1', state: 'cancelled', agent: 'claude' }, result: null as unknown }))
vi.mock('./ask', () => ({ useAsks: () => ({ asks: [ask] }), isRunning: () => false, AGENT_NAMES: {} }))
vi.mock('./ProposedFile', () => ({ ProposedFileView: () => null }))
vi.mock('../markdown/MarkdownView', () => ({ MarkdownView: () => null }))
const page = () => renderToStaticMarkup(createElement(Result, { askId: 'a1' }))

it('a stopped ask names what was put back, what was left and where the copies are', () => {
  expect(page()).toContain('You stopped this ask.')
  expect(page()).not.toContain('Copies are')
  ask.result = { put_back: ['src/b.py'], left: ['a.py'], notes: ['c.py is too large'], folder: '~/.hpc-hub/asks/a1' }
  for (const text of ['Put back as they were:', 'src/b.py', 'left as they are:', 'a.py', 'c.py is too large', '~/.hpc-hub/asks/a1']) {
    expect(page()).toContain(text)
  }
})
