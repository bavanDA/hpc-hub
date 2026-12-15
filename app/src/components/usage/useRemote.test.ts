// One backend call for a Usage tab (useRemote.ts). Review of PR 12: the Queues tab sent fresh: tick > 0, and the
// tick never went back, so after one Refresh every later visit to the tab read the whole cluster again, past the
// backend's copy of the last minute; and that first Refresh changed the call's params, so the tab said Loading
// instead of keeping its cards. There is no DOM here: the hook runs with React's useState, useRef and useEffect
// kept in this file, an effect run after each draw whose deps changed.
import { beforeEach, describe, expect, it, vi } from 'vitest'

const calls: Record<string, unknown>[] = []
let answers: ((v: unknown) => void)[] = []
const slots: unknown[] = []
let at = 0
let effects: (() => void)[] = []

vi.mock('react', async (real) => {
  const react = await real<typeof import('react')>()
  return {
    ...react,
    useState: (first: unknown) => {
      const i = at++
      if (!(i in slots)) slots[i] = first
      return [slots[i], (v: unknown) => { slots[i] = v }]
    },
    useRef: (first: unknown) => {
      const i = at++
      if (!(i in slots)) slots[i] = { current: first }
      return slots[i]
    },
    useEffect: (run: () => void | (() => void), deps: unknown[]) => {
      const i = at++
      const was = slots[i] as { deps: unknown[]; stop?: void | (() => void) } | undefined
      if (was && deps.every((d, k) => Object.is(d, was.deps[k]))) return
      effects.push(() => { if (was?.stop) was.stop(); slots[i] = { deps, stop: run() } })
    },
  }
})
vi.mock('../../rpc', () => ({
  call: (_method: string, params: Record<string, unknown>) => {
    calls.push(params)
    return new Promise((resolve) => answers.push(resolve))
  },
}))

const { useRemote } = await import('./useRemote')

type Got = ReturnType<typeof useRemote<string>>
/** A component using the hook, drawn once, then its effects run. */
function QueuesTab(params: Record<string, unknown> | null, tick: number): Got {
  at = 0
  effects = []
  const got = useRemote<string>('usage.busy', params, tick, { fresh: true })
  for (const run of effects) run()
  return got
}
const answer = async (v: string) => { for (const a of answers) a(v); answers = []; await Promise.resolve() }

beforeEach(() => { calls.length = 0; answers = []; slots.length = 0 })

describe('a Usage tab asks the backend for fresh data', () => {
  it('only when Refresh is pressed, and keeps showing the last answer while it comes', async () => {
    const q = { cluster: 'wulver' }
    QueuesTab(q, 0)
    expect(calls).toEqual([{ cluster: 'wulver' }])  // the first look: the backend's copy of the last minute serves
    await answer('cards')
    expect(QueuesTab(q, 0)).toEqual({ data: 'cards', error: '', loading: false })
    const during = QueuesTab(q, 1)  // Refresh pressed
    expect(calls[1]).toEqual({ cluster: 'wulver', fresh: true })
    expect(QueuesTab(q, 1)).toEqual({ data: 'cards', error: '', loading: true })  // the old cards stay, not Loading
    expect(during.data).toBe('cards')
    await answer('new cards')
    expect(QueuesTab(q, 1)).toEqual({ data: 'new cards', error: '', loading: false })
  })

  it('not on a later visit to the tab, after a Refresh long ago', async () => {
    const q = { cluster: 'wulver' }
    QueuesTab(q, 0)
    QueuesTab(q, 1)  // Refresh pressed
    await answer('cards')
    QueuesTab(null, 1)  // another tab
    QueuesTab(null, 2)  // Refresh pressed there
    QueuesTab(q, 2)  // back on the Queues tab
    expect(calls).toEqual([{ cluster: 'wulver' }, { cluster: 'wulver', fresh: true }, { cluster: 'wulver' }])
  })

  it('not when the params change with the same tick (another cluster)', () => {
    QueuesTab({ cluster: 'wulver' }, 3)
    QueuesTab({ cluster: 'delta' }, 3)
    expect(calls).toEqual([{ cluster: 'wulver' }, { cluster: 'delta' }])
  })
})

describe('the Queues tab', () => {
  it('asks for fresh data by Refresh only, not by its params', async () => {
    const usage = (await import('../../pages/Usage.tsx?raw')).default
    expect(usage).toContain("useRemote<Busy>('usage.busy', id && single && tab === 'load' ? { cluster: id } : null, tick,\n    { fresh: true })")
    expect(usage).not.toContain('fresh: tick')
  })
})
