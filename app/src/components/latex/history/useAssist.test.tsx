// Stop of the paper's agent: one that runs on is shown as running, and only one that ended as stopped.
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { testPage } from '../../../testPage'
import { useAssist } from './useAssist'

const h = vi.hoisted(() => ({ told: [] as string[], cancel: async (): Promise<boolean> => true,
  event: (() => {}) as (e: unknown) => void }))
vi.mock('../../../rpc', () => ({ on: () => () => {}, call: vi.fn(async (method: string) =>
  method === 'latex.agent_write' ? { id: 'ab12cd', node: 'n0001', label: 'Claude', agent: 'claude' }
    : method === 'latex.agent_cancel' ? h.cancel() : { notes: [], user: '', root: '' }) }))
vi.mock('../../../hooks', () => ({ useEvent: (_: string, fn: (e: unknown) => void) => { h.event = fn } }))
vi.mock('../../useToast', () => ({ useToast: () => (text: string) => { h.told.push(text) } }))
vi.mock('./agent/agentChoice', () => ({ chooseAgent: vi.fn(), useAgentChoice: () => CHOICE }))
const CHOICE = vi.hoisted(() => ({ agent: 'claude', agents: [{ id: 'claude', name: 'Claude' }], split: false }))

const WHERE = { cluster: 'c', folder: '~/paper' }
const RUNS_ON = 'The agent on n0001 still runs.'
let root: Root
let got: ReturnType<typeof useAssist>
function Page() {
  got = useAssist({ where: WHERE, clusterName: 'C', guard: (_, run) => run(), waiting: false, inHistory: true,
    showHistory: () => {} } as Parameters<typeof useAssist>[0])
  return null
}
beforeEach(async () => {
  const page = testPage({ height: 600, isList: () => false, row: () => 40 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  h.told.length = 0
  h.cancel = async () => true
  const host = (page.page.document as unknown as { createElement: (n: string) => HTMLElement }).createElement('div')
  root = createRoot(host)
  await act(async () => { root.render(<Page />) })
  await act(async () => { got.write() })
})
afterEach(async () => {
  await act(async () => { root.unmount() })
  vi.unstubAllGlobals()
})
const stage = () => got.jobs[0].stage
const ends = () => h.event({ ...WHERE, id: 'ab12cd', done: true, ok: false, cancelled: true, seconds: 3 })

it('one that stops is shown as stopped', async () => {
  await act(async () => { got.cancel('ab12cd') })
  expect([stage(), h.told]).toEqual(['cancelled', []])
})

it('one that runs on is shown as running, with why, until it ends', async () => {
  h.cancel = async () => { throw new Error(RUNS_ON) }
  await act(async () => { got.cancel('ab12cd') })
  expect([stage(), h.told]).toEqual(['running', [RUNS_ON]])
  await act(async () => { ends() })
  expect(stage()).toBe('cancelled')
})

it('one that ended before the answer came stays stopped', async () => {
  h.cancel = async () => { ends(); throw new Error(RUNS_ON) }
  await act(async () => { got.cancel('ab12cd') })
  expect(stage()).toBe('cancelled')
})
