import { beforeEach, expect, it, vi } from 'vitest'

import { cancelAsk, getAsk, isRunning, loadResult, startAsk } from './ask'

const call = vi.hoisted(() => vi.fn())
vi.mock('../../rpc', () => ({ call: (...args: unknown[]) => call(...args) }))
vi.mock('./watch', () => ({ expectAgentChange: () => {}, expectNoChange: () => {} }))
beforeEach(() => { call.mockReset(); vi.stubGlobal('window', { setInterval: () => 1 }) })

it('an ask that could not be stopped stays running, says why, and can be stopped again', async () => {
  call.mockResolvedValueOnce('a1')
  await startAsk({ cluster: 'wulver', path: '/p/a.py', agent: 'claude', kind: 'explain', question: '' })
  call.mockRejectedValueOnce(new Error('It still runs'))
  await cancelAsk('a1')
  expect(isRunning(getAsk('a1')!)).toBe(true)
  expect(getAsk('a1')!.error).toBe('It still runs')
  call.mockResolvedValueOnce({})
  vi.stubGlobal('clearInterval', () => {})
  await cancelAsk('a1')
  expect(getAsk('a1')!.status.state).toBe('cancelled')
  call.mockResolvedValueOnce({ state: 'running' })  // the files aren't put back yet
  await loadResult('a1')
  expect(getAsk('a1')!.result).toBe(null)
  call.mockResolvedValueOnce({ state: 'cancelled', put_back: ['a.py'] })
  await loadResult('a1')
  expect(getAsk('a1')!.result!.put_back).toEqual(['a.py'])
})
