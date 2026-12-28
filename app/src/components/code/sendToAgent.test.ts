// A question about a file sent to an agent that runs in a tab: only to one that still runs, and nothing is lost when it is refused.
import { beforeEach, describe, expect, it, vi } from 'vitest'

import phoneAgents from '../../../../mobile/src/parts/agents/Running.tsx?raw'
import phoneTab from '../../../../mobile/src/parts/terminal/sessionMenu.tsx?raw'
import desktop from '../terminals/SessionMenu.tsx?raw'
import form from './AskForm.tsx?raw'
import panel from './desktop/AskPanel.tsx?raw'

const h = vi.hoisted(() => ({ screens: {} as Record<string, unknown>, refuse: '' }))
vi.mock('../../rpc', () => ({
  on: () => () => {},
  call: vi.fn(async (m: string, a: { session: string }) => {
    if (m === 'chat.screen') {
      const s = h.screens[a.session]
      if (!s) throw new Error('no answer')
      return s
    }
    if (m === 'terminals.send' && h.refuse) throw new Error(h.refuse)
    return null
  }),
}))
const watch = vi.hoisted(() => ({ expected: new Set<string>() }))
vi.mock('./watch', () => ({
  expectAgentChange: (k: string) => { watch.expected.add(k) }, expectNoChange: (k: string) => { watch.expected.delete(k) },
}))

import { sendToAgent, stillRunning, type RunningAgent } from './ask'

const tab = (session: string): RunningAgent => ({ cluster: 'wulver', session, node: 'n0042', agent: 'claude', label: session })
const ctx = { cluster: 'wulver', path: '/home/jdoe/a.py' }

describe('asking an agent that runs', () => {
  beforeEach(() => { h.refuse = ''; watch.expected.clear() })
  it('offers only the tabs whose agent still runs', async () => {
    h.screens = { idle: { busy: false, box: true }, busy: { busy: true }, ended: { ended: true }, gone: { gone: true },
      shell: { lost: true } }
    const got = await stillRunning(['idle', 'busy', 'ended', 'gone', 'shell', 'silent'].map(tab))
    expect(got.map((r) => r.session)).toEqual(['idle', 'busy'])
  })
  it('a refusal is passed on, and no change of the file is put down to the agent', async () => {
    h.refuse = 'Claude has ended here'
    await expect(sendToAgent(tab('a'), ctx, 'free', 'why?', '', 'f')).rejects.toThrow('has ended')
    expect(watch.expected.size).toBe(0)
    h.refuse = ''
    await sendToAgent(tab('a'), ctx, 'free', 'why?', '', 'f')
    expect(watch.expected).toEqual(new Set(['f']))
  })
  it('the form keeps what you wrote when it is refused', () => {
    const caught = form.slice(form.indexOf('async function go()'), form.indexOf('async function paste('))
    expect(caught).toContain('setProblem((e as Error).message)')
    expect(caught).not.toMatch(/setQuestion\(|setError\(/)
  })
  it('after a refusal the list is looked at again, and an agent that is gone is no longer picked', () => {
    expect(form).toContain('if (target) onRefused?.()')
    expect(form).toContain("if (to && !running.some((r) => r.session === to)) setTo('')")
    expect(panel).toContain('onRefused={() => setLook((n) => n + 1)}')
    expect(panel).toContain('}, [cluster, look])')
  })
})

describe('Rename with the chat', () => {
  it('asks for it on the computer and the phone, and says until closed why the chat kept its name', () => {
    for (const menu of [desktop, phoneTab, phoneAgents]) {
      expect(menu).toMatch(/run\('terminals\.rename', \{ label, kind: \w+\.kind, chat \}/)
      expect(menu).toContain('if (note) toast(note, { stay: true })')
    }
  })
})
