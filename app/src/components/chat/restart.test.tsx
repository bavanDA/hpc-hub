// Restart in an agent tab (2026-12-16 owner: "each chat should have restart button as well"): offered while the tab's
// session runs, never once it is over (its card offers Continue); a press while the agent replies asks first.
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { en } from '../../i18n'
import view from './ChatView.tsx?raw'
import button from './RestartButton.tsx?raw'
import terminalView from '../terminals/TerminalView.tsx?raw'

const h = vi.hoisted(() => ({ calls: [] as { method: string; args: Record<string, unknown> }[],
  answer: (_force: boolean): unknown => ({ restarted: true, resumed: true }) }))
vi.mock('../../rpc', () => ({
  call: (method: string, args: Record<string, unknown>) => {
    h.calls.push({ method, args })
    return Promise.resolve(h.answer(!!args.force))
  },
  on: () => () => {},
}))
vi.mock('./useChat', () => ({ pressed: (_key: string, press: () => Promise<unknown>) => press() }))

const { offersRestart, restartAgent } = await import('./restart')
const { RestartButton } = await import('./RestartButton')

const TAB = { key: 't1', cluster: 'wulver', session: 'hpchub-claude-123-3f2a9c1e', node: 'n0042', title: 'Claude · thesis',
  ended: false }
const words = en.terminals.chat.restart

beforeEach(() => { h.calls = []; h.answer = () => ({ restarted: true, resumed: true }) })

describe('where Restart is offered', () => {
  it('on an agent tab whose session runs', () => {
    expect(offersRestart(TAB, false)).toBe(true)
  })

  it.each([
    ['its session is over (ended, or its node gone)', TAB, true],
    ['its terminal ended here', { ...TAB, ended: true }, false],
    ['no cluster', { ...TAB, cluster: '' }, false],
    ['no session', { ...TAB, session: '' }, false],
  ])('not when %s', (_, tab, over) => {
    expect(offersRestart(tab, over)).toBe(false)
  })

  it('in the chat top bar, on a phone too, and in the agent tab\'s Terminal bar', () => {
    expect(view).toContain('const restart = offersRestart(tab, over) && <RestartButton tab={tab} who={who} phone={phone} />')
    expect(view).toContain("restart ? [{ label: t('terminals.chat.restart.menu', { who }), onClick: restartNow }] : []")
    expect(view).toContain('{controls}{limits}{usage}{restart}')
    // the Terminal view has the chat's own bar
    expect(terminalView).toMatch(/<ChatView tab=\{tab\}[^>]*terminal=\{!chat\}/)
  })

  it('draws a Restart button that names the agent', () => {
    const out = renderToStaticMarkup(<RestartButton tab={TAB} who="ChatGPT" />)
    expect(out).toContain('>Restart</span></button>')
    expect(out).toContain('title="Restart ChatGPT here and continue this chat"')
  })

  it('says Continue where the agent has ended and its session goes on', () => {
    expect(renderToStaticMarkup(<RestartButton tab={TAB} who="Claude" label="Continue" />)).toContain('>Continue</span></button>')
    expect(view).toContain("{offersRestart(tab, over) && <RestartButton tab={tab} who={who} phone={phone} label={t('common.continue')} />}")
    expect(view).toContain('{screen?.ended && !over && (')
    expect(en.terminals.chat.view.agentEnded).toBe('{who} has ended here. Your chat is kept.')
  })
})

describe('a press', () => {
  it('restarts the tab\'s own session on its node, and says the same chat goes on', async () => {
    expect(await restartAgent(TAB, false)).toBe('done')
    expect(h.calls).toEqual([{ method: 'tools.agent_restart', args: { cluster: 'wulver',
      session: 'hpchub-claude-123-3f2a9c1e', node: 'n0042', title: 'Claude · thesis', force: false } }])
  })

  it('asks first while the agent replies, and restarts once you say so', async () => {
    h.answer = (force) => force ? { restarted: true, resumed: true } : { restarted: false, busy: true }
    expect(await restartAgent(TAB, false)).toBe('ask')
    expect(await restartAgent(TAB, true)).toBe('done')
    expect(h.calls.map((c) => c.args.force)).toEqual([false, true])
    expect(button).toContain("if (got === 'ask') setAsking(true)")
    expect(button).toContain("text={t('terminals.chat.restart.confirmText')}")
    expect(button).toContain('onConfirm={() => void restart(true)}')
    expect(words.confirmText).toBe('The current reply stops.')
    expect(words.confirmTitle).toBe('Restart {who}?')
  })

  it('says so when no chat was saved yet and it started as it first did', async () => {
    h.answer = () => ({ restarted: true, resumed: false })
    expect(await restartAgent(TAB, false)).toBe('fresh')
  })
})
