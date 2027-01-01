// A look that does not get through is asked again: the install or sign-in goes on at the cluster.
import { createElement } from 'react'
import { renderToString } from 'react-dom/server'
import { beforeEach, expect, it, vi } from 'vitest'

const call = vi.hoisted(() => vi.fn())
vi.mock('../../rpc', () => ({ call, on: () => () => {} }))
vi.mock('../app/openLink', () => ({ openLink: vi.fn() }))
import { cancelWork, pickWay, startWork, useSignedInAt } from './work'

const W = { kind: 'install', step: 'run', percent: -1, lines: [], url: '', code: '', paste: false, waiting: false, error: '' }
let looks: (() => Promise<unknown>)[]
beforeEach(() => {
  vi.useFakeTimers()
  call.mockReset()
  call.mockImplementation((m: string) => (m === 'tools.work' ? (looks.shift() ?? (() => Promise.resolve(W)))() : Promise.resolve({})))
})

it('goes on after a look that failed', async () => {
  const ended = vi.fn(), failed = vi.fn()
  looks = [() => Promise.reject(new Error('Connect to Wulver first')), () => Promise.resolve({ ...W, step: 'done' })]
  startWork('wulver', 'claude', 'install', ended, undefined, failed)
  await vi.advanceTimersByTimeAsync(4000)
  expect(ended).toHaveBeenCalledOnce()
  expect(failed).not.toHaveBeenCalled()
})

it('says what failed on the cluster, and gives up after ten minutes without an answer', async () => {
  const failed = vi.fn()
  looks = [() => Promise.resolve({ ...W, step: 'fail', error: 'no space' })]
  startWork('wulver', 'uv', 'install', () => {}, undefined, failed)
  await vi.advanceTimersByTimeAsync(10)
  expect(failed).toHaveBeenCalledWith('no space')
  looks = Array.from({ length: 400 }, () => () => Promise.reject(new Error('gone away')))
  startWork('wulver', 'uv', 'install', () => {}, undefined, failed)
  await vi.advanceTimersByTimeAsync(11 * 60_000)
  expect(failed).toHaveBeenLastCalledWith('gone away')
})

it('a picked way to sign in goes to the cluster, and one that is refused is said', async () => {
  const failed = vi.fn(), yourTurn = vi.fn()
  looks = [() => Promise.resolve({ ...W, choices: ['One', 'Two'] })]
  startWork('wulver', 'cursor', 'signin', () => {}, yourTurn, failed)
  await vi.advanceTimersByTimeAsync(10)
  expect(yourTurn).toHaveBeenCalledOnce()
  call.mockImplementation((m: string) => (m === 'tools.work_pick' ? Promise.reject(new Error('gone')) : Promise.resolve(W)))
  pickWay('wulver', 'cursor', 'Two')
  await vi.advanceTimersByTimeAsync(10)
  expect(call).toHaveBeenCalledWith('tools.work_pick', { cluster: 'wulver', tool: 'cursor', choice: 'Two' })
  expect(failed).toHaveBeenCalledWith('gone')
})

it('begun again, the answer to the first one is dropped', async () => {
  const first = vi.fn(), second = vi.fn()
  let late: (w: unknown) => void = () => {}
  looks = [() => new Promise((r) => { late = r })]
  startWork('wulver', 'agy', 'install', first)
  await vi.advanceTimersByTimeAsync(10)
  startWork('wulver', 'agy', 'install', second)
  late({ ...W, step: 'done' })
  await vi.advanceTimersByTimeAsync(10)
  expect(first).not.toHaveBeenCalled()
  expect(second).not.toHaveBeenCalled()
})

it('notes when a sign-in went through, and neither one that failed nor one you cancelled', async () => {
  const at = () => { let n = 0; renderToString(createElement(() => { n = useSignedInAt('wulver', 'gh'); return null })); return n }
  looks = [() => Promise.resolve({ ...W, kind: 'signin', step: 'fail', error: 'the code ran out' })]
  startWork('wulver', 'gh', 'signin', () => {})
  await vi.advanceTimersByTimeAsync(10)
  startWork('wulver', 'gh', 'signin', () => {})
  cancelWork('wulver', 'gh')
  await vi.advanceTimersByTimeAsync(3000)
  expect(at()).toBe(0)
  looks = [() => Promise.resolve({ ...W, kind: 'signin', step: 'done' })]
  startWork('wulver', 'gh', 'install', () => {})
  await vi.advanceTimersByTimeAsync(10)
  expect(at()).toBe(Date.now() - 10)
})
