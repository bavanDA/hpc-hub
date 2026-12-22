// The Usage card's numbers: each agent's part comes by itself, and what is known stays shown.
import { beforeEach, describe, expect, it, vi } from 'vitest'

type Ask = { agent: string; fresh: boolean; give: (r: unknown) => void; fail: () => void }
const h = vi.hoisted(() => ({ asks: [] as Ask[] }))
vi.mock('../../rpc', () => ({
  call: (_m: string, a: { agent: string; fresh: boolean }) =>
    new Promise((give, no) => h.asks.push({ agent: a.agent, fresh: a.fresh, give, fail: () => no(new Error('no answer')) })),
}))

const { forgetUsage, partOf, readAll, readUsage, usageOf } = await import('./usageStore')
const card = (id: string, as_of: number, left: number, stale = false) => ({ id, name: id, plan: '', as_of, stale,
  windows: [{ label: 'Weekly', left, resets_at: 0, reset_since: false }], untouched: [] })
const part = (id: string, cluster = 'c') => partOf(usageOf(cluster), id)
const ask = (agent: string, fresh: boolean) => h.asks.filter((a) => a.agent === agent && a.fresh === fresh).at(-1)!
const settle = () => new Promise((r) => setTimeout(r))

beforeEach(() => { h.asks = []; forgetUsage() })

describe('usage numbers', () => {
  it('one agent answers while another hangs', async () => {
    readAll('c', ['claude', 'codex'])
    ask('codex', true).give({ agents: [card('codex', 100, 70)], failed: [] })
    await settle()
    expect(part('codex').card?.windows[0].left).toBe(70)
    expect(part('claude')).toMatchObject({ card: null, busy: 2 })
  })

  it('the same read never runs twice at once, and runs again after its answer', async () => {
    void readUsage('c', 'claude', true); void readUsage('c', 'claude', true)
    expect(h.asks).toHaveLength(1)
    h.asks[0].give({ agents: [] })
    await settle()
    void readUsage('c', 'claude', true)
    expect(h.asks).toHaveLength(2)
  })

  it('what is known stays while it is asked again, and after a try that fails', async () => {
    void readUsage('c', 'claude', true); h.asks[0].give({ agents: [card('claude', 100, 40)] }); await settle()
    readAll('c', ['claude'])
    expect(h.asks.slice(1).map((a) => a.fresh)).toEqual([true])  // no saved read: there is a number to show
    expect(part('claude')).toMatchObject({ busy: 1, card: { as_of: 100 } })
    h.asks[1].fail(); await settle()
    expect(part('claude')).toMatchObject({ busy: 0, failed: 'now', card: { as_of: 100 } })
  })

  it('an older saved copy never replaces a newer number, nor hides that asking failed', async () => {
    void readUsage('c', 'codex', true); h.asks[0].give({ agents: [card('codex', 200, 10, true)] }); await settle()
    void readUsage('c', 'codex', false); h.asks[1].give({ agents: [card('codex', 100, 90)] }); await settle()
    expect(part('codex')).toMatchObject({ failed: 'now', card: { as_of: 200 } })
  })

  it('a read that fails is not "no agents", and an agent signed out goes away', async () => {
    void readUsage('c', 'agy', false); h.asks[0].give({ agents: [], failed: ['agy'] }); await settle()
    expect(part('agy')).toMatchObject({ read: false, failed: 'saved' })
    void readUsage('c', 'agy', true); h.asks[1].give({ agents: [card('agy', 5, 5)] }); await settle()
    void readUsage('c', 'agy', true); h.asks[2].give({ agents: [] }); await settle()
    expect(part('agy')).toEqual({ card: null, read: true, busy: 0, failed: '' })
  })

  it('a sign-in written since then never brings older numbers, and is kept with them', async () => {
    void readUsage('c', 'codex', true); h.asks[0].give({ agents: [card('codex', 200, 10)] }); await settle()
    void readUsage('c', 'codex', false); h.asks[1].give({ agents: [{ ...card('codex', 100, 90), since: 300 }] }); await settle()
    expect(part('codex')).toMatchObject({ failed: '', card: { as_of: 200, since: 300, windows: [{ left: 10 }] } })
    void readUsage('c', 'codex', true); h.asks[2].give({ agents: [{ ...card('codex', 400, 80), since: 300 }] }); await settle()
    expect(part('codex').card?.windows[0].left).toBe(80)
  })

  it('"no plan limits" replaces known numbers only after a new sign-in', async () => {
    const none = { ...card('claude', 200, 0), windows: [], no_limits: true }
    void readUsage('c', 'claude', true); h.asks[0].give({ agents: [card('claude', 100, 60)] }); await settle()
    void readUsage('c', 'claude', true); h.asks[1].give({ agents: [none] }); await settle()
    expect(part('claude').card?.windows[0].left).toBe(60)
    void readUsage('c', 'claude', true); h.asks[2].give({ agents: [{ ...none, since: 150 }] }); await settle()
    expect(part('claude').card).toMatchObject({ no_limits: true, windows: [] })
  })

  it('a new answer wins though its time is earlier: the cluster clock was ahead and is set right', async () => {
    for (const [as_of, left] of [[900, 90], [100, 80]]) {
      void readUsage('c', 'claude', true); h.asks.at(-1)!.give({ agents: [card('claude', as_of, left)] }); await settle()
    }
    expect(part('claude').card).toMatchObject({ as_of: 100, windows: [{ left: 80 }] })
    void readUsage('c', 'claude', true); h.asks[2].give({ agents: [card('claude', 50, 70, true)] }); await settle()
    expect(part('claude').card?.as_of).toBe(100)  // an old one still doesn't
  })

  it('each cluster has its own numbers', async () => {
    void readUsage('a', 'claude', false); h.asks[0].give({ agents: [card('claude', 1, 1)] }); await settle()
    expect(part('claude', 'b').card).toBeNull()
  })
})
