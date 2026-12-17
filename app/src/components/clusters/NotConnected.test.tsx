// A page while its cluster isn't connected yet (2026-12-08 report: signed in to Delta, the job waiting in the queue,
// and the Jobs page said "Connecting to Delta" with Stop signing in). Waiting for a node is said as that, with the
// cluster card's Stop waiting (clusters.stop_waiting, which says when the job couldn't be stopped); every other
// busy step still says Connecting with Stop signing in. There is no DOM here: the page is drawn by calling its
// parts, with React's useState kept in this file, and a button is pressed by calling its onClick.
import { isValidElement, type ReactElement, type ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { en } from '../../i18n'
import type { Cluster, Session, State } from '../../types/clusters'
import { NotConnected } from './NotConnected'

const calls: [string, Record<string, unknown>][] = []
const toasts: unknown[][] = []
let answer: () => Promise<unknown> = () => Promise.resolve(null)

vi.mock('react', async (real) => {
  const react = await real<typeof import('react')>()
  return { ...react, useState: (first: unknown) => [typeof first === 'function' ? first() : first, () => {}], useEffect: () => {} }
})
vi.mock('../../rpc', () => ({
  call: (method: string, params: Record<string, unknown>) => { calls.push([method, params]); return answer() },
}))
vi.mock('../useToast', () => ({ useToast: () => (...args: unknown[]) => { toasts.push(args) } }))
vi.mock('../../nav', () => ({ useGo: () => () => {} }))

type El = ReactElement<Record<string, unknown>>
const N = en.clusters.notConnected
/** A line with the cluster's short name in it ("(missing)" for a line this build doesn't have). */
const named = (line: string | undefined) => (line ?? '(missing)').replace('{name}', 'Delta')
const CLUSTER: Cluster = { id: 'delta', name: 'Example Delta', short: 'Delta', host: 'login.example.edu' } as Cluster

/** The element with function components drawn, down to plain elements. */
function draw(node: ReactNode): ReactNode {
  if (Array.isArray(node)) return node.map(draw)
  if (!isValidElement(node)) return node
  const el = node as El
  if (typeof el.type === 'function') return draw((el.type as (p: unknown) => ReactNode)(el.props))
  const props: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(el.props)) props[k] = isValidElement(v) || Array.isArray(v) ? draw(v as ReactNode) : v
  return { ...el, props } as El
}

/** Every piece of text on the page, in order. */
function words(node: unknown): string[] {
  if (typeof node === 'string' || typeof node === 'number') return [String(node)]
  if (Array.isArray(node)) return node.flatMap(words)
  if (!isValidElement(node)) return []
  return Object.entries((node as El).props).flatMap(([k, v]) => (k === 'children' || isValidElement(v) ? words(v) : []))
}

function buttons(node: unknown): El[] {
  if (Array.isArray(node)) return node.flatMap(buttons)
  if (!isValidElement(node)) return []
  const el = node as El
  const own = el.type === 'button' ? [el] : []
  return [...own, ...Object.values(el.props).flatMap(buttons)]
}

function page(state: State, extra: Partial<Session> = {}, compact = false) {
  const session: Session = { id: 'delta', state, ...extra }
  const tree = draw(NotConnected({ cluster: CLUSTER, session, what: 'jobs', compact }))
  return { text: words(tree).join(' '), buttons: buttons(tree) }
}

beforeEach(() => {
  calls.length = 0
  toasts.length = 0
  answer = () => Promise.resolve(null)
})

describe('a cluster waiting for a node', () => {
  it('says it is waiting for a node, with the job in the queue, not that it is connecting', () => {
    const { text } = page('Requesting compute node', { detail: 'Job 12345 waiting in queue' })
    expect(text).toContain(named(N.waitingFor))
    expect(text).toContain('Job 12345 waiting in queue')
    expect(text).not.toContain(named(N.connectingTitle))
    expect(text).not.toContain(en.clusters.signIn.stop)
  })

  it('offers Stop waiting, which stops the request the way the cluster card does', async () => {
    const { text, buttons: [stop] } = page('Requesting compute node', { detail: 'Job 12345 waiting in queue' })
    expect(text).toContain(en.clusters.card.stopWaiting)
    await (stop.props.onClick as () => Promise<unknown>)()
    expect(calls).toEqual([['clusters.stop_waiting', { cluster: 'delta' }]])
  })

  it('says when the job could not be stopped, with Try again for that job', async () => {
    answer = () => Promise.reject(Object.assign(new Error('Couldn\'t stop job 12345. It may still be running.'),
      { kind: 'stop-failed', details: { job: '12345' } }))
    const { buttons: [stop] } = page('Requesting compute node')
    await (stop.props.onClick as () => Promise<unknown>)()
    expect(toasts).toHaveLength(1)
    const [message, opts] = toasts[0] as [string, { action: { run: () => void } }]
    expect(message).toContain('12345')
    answer = () => Promise.resolve(null)
    opts.action.run()
    expect(calls.at(-1)).toEqual(['clusters.stop_waiting', { cluster: 'delta', job: '12345' }])
  })

  it('says waiting in the short form a page shows in a corner too', () => {
    const { text } = page('Requesting compute node', {}, true)
    expect(text).toContain(named(N.waitingFor))
    expect(text).not.toContain(named(N.connectingTo))
  })

  it('shows the estimated start time while waiting when Slurm provides one', () => {
    const soon = new Date(Date.now() + 15 * 60_000).toISOString()
    const full = page('Requesting compute node', {
      detail: 'Waiting for a node (job 812345)',
      waiting_start: soon,
      waiting_reason: 'Waiting: not enough free nodes yet',
    }).text
    expect(full).toContain('Estimated start:')
    expect(full).toContain('Waiting: not enough free nodes yet')
    expect(full).not.toMatch(/[—–]/)  // the detail and the estimate are joined without a dash
    const short = page('Requesting compute node', { waiting_start: soon }, true).text
    expect(short).toContain('Estimated start:')
  })

  it('has no dash in its words', () => {
    expect(N.waitingFor).toBeTruthy()
    expect(N.waitingFor).not.toMatch(/[—–]/)
  })
})

describe('the other steps of signing in are unchanged', () => {
  for (const state of ['Connecting VPN', 'Signing in', 'Approve Duo on your phone'] as State[]) {
    it(`${state}: Connecting, and Stop signing in cancels the sign in`, async () => {
      const { text, buttons: [stop] } = page(state)
      expect(text).toContain(named(N.connectingTitle))
      expect(text).toContain(en.clusters.signIn.stop)
      expect(text).not.toContain(named(N.waitingFor))
      await (stop.props.onClick as () => Promise<unknown>)()
      expect(calls).toEqual([['clusters.cancel', { cluster: 'delta' }]])
    })
  }
})
