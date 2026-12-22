// Reset and Uninstall in steps: what asks for permission, then the removal, only while the window still waits.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { PERMISSION_MS, removeHub, REMOVE_MS } from './removal'

type Answer = (params: unknown) => Promise<unknown>
const backend = (answers: Record<string, Answer>) => {
  const calls: [string, unknown][] = []
  const call = <T,>(method: string, params: object = {}) => {
    calls.push([method, params])
    return (answers[method] ?? (() => Promise.resolve(null)))(params) as Promise<T>
  }
  return { calls, call }
}
const never = () => new Promise<unknown>(() => {})

describe('removing HPC Hub', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('asks for the removal only after what needs permission', async () => {
    const { calls, call } = backend({ 'app.uninstall': async () => ({ ready: 7 }) })
    await removeHub(call, 'app.uninstall', { erase: true }, true, 'no answer')
    expect(calls).toEqual([['app.uninstall', { erase: true }], ['app.remove', { ready: 7 }]])
  })
  it('waits for a permission prompt as long as the backend does', async () => {
    const late = new Promise((ok) => setTimeout(() => ok({ ready: 1 }), PERMISSION_MS))
    const { calls, call } = backend({ 'app.uninstall': () => late })
    const done = removeHub(call, 'app.uninstall', { erase: true }, true, 'no answer')
    await vi.advanceTimersByTimeAsync(PERMISSION_MS)
    await done
    expect(calls.at(-1)).toEqual(['app.remove', { ready: 1 }])
  })
  it('once it gave up, an answer that comes later removes nothing', async () => {
    let answer: (v: unknown) => void = () => {}
    const { calls, call } = backend({ 'app.uninstall': () => new Promise((ok) => { answer = ok }) })
    const done = expect(removeHub(call, 'app.uninstall', { erase: true }, true, 'no answer')).rejects.toThrow('no answer')
    await vi.advanceTimersByTimeAsync(PERMISSION_MS + REMOVE_MS)
    await done
    answer({ ready: 1 })
    await vi.advanceTimersByTimeAsync(1000)
    expect(calls.map(([m]) => m)).toEqual(['app.uninstall', 'app.remove_stop'])
  })
  it('a No stops there', async () => {
    const { calls, call } = backend({ 'app.uninstall': () => Promise.reject(new Error('You chose No')) })
    await expect(removeHub(call, 'app.uninstall', { erase: true }, true, 'no answer')).rejects.toThrow('You chose No')
    expect(calls.map(([m]) => m)).toEqual(['app.uninstall', 'app.remove_stop'])
  })
  it('a removal that gave no answer is stopped, and without a prompt the wait is short', async () => {
    const { calls, call } = backend({ 'app.reset': async () => ({ ready: 2 }), 'app.remove': never,
      'app.remove_stop': () => Promise.reject(new Error('gone')) })
    const done = expect(removeHub(call, 'app.reset', { asked: false }, false, 'no answer')).rejects.toThrow('no answer')
    await vi.advanceTimersByTimeAsync(REMOVE_MS)
    await done
    expect(calls.map(([m]) => m)).toEqual(['app.reset', 'app.remove', 'app.remove_stop'])
  })
})
