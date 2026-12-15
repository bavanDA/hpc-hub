// Request new node while HPC Hub's own node still runs: the Get a node window asks first (n0042 is still running),
// Give back ends that job and then asks for the new one, Keep asks beside it and says where to end it. No question
// without a live node of the app's own.
import { isValidElement, type ReactElement, type ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Cluster, Session } from '../../types/clusters'
import { ConfirmDialog } from '../e/ConfirmDialog'
import dialogSource from './ComputeDialog.tsx?raw'

const h = vi.hoisted(() => {
  (globalThis as { window?: unknown }).window ??= globalThis  // platform.ts looks at window
  return { sessions: {} as Record<string, Session> }
})
vi.mock('../../rpc', () => ({ call: () => new Promise(() => {}), on: () => () => {} }))
vi.mock('./store', () => ({
  clusterSnapshot: () => ({ sessions: h.sessions }), putCluster: () => {},
  useClusters: () => ({ clusters: [], sessions: h.sessions }),
}))
vi.mock('./node/NodeFields', () => ({ NodeFields: () => null }))  // the form: not what this is about
vi.mock('../ui/OnTop', () => ({ OnTop: ({ children }: { children: ReactNode }) => children }))

const { ComputeDialog } = await import('./ComputeDialog')
const { afterRequest, freshArgs, ownLiveNode } = await import('./freshNode')
const { StillRunning } = await import('./StillRunning')

type El = ReactElement<Record<string, unknown>>
const WULVER = { id: 'wulver', name: 'Wulver', short_name: 'Wulver', host: 'login.example.edu',
  profile: { cpus: 2, mem_gb: 8, time: '04:00:00', partition: 'general', account: 'ab12', qos: 'standard' },
  ask_node: false } as unknown as Cluster
const own = (more: Partial<Session> = {}): Session =>
  ({ id: 'wulver', state: 'Connected', connected: true, node: 'n0042', job: '812399', owned: true, ...more })
const html = (fresh: boolean) =>
  renderToStaticMarkup(<ComputeDialog cluster={WULVER} fresh={fresh} onClose={() => {}} />).replaceAll('&#x27;', "'")
const TITLE = 'n0042 is still running'

beforeEach(() => { h.sessions = {} })

describe('the question', () => {
  it('comes first when HPC Hub\'s own node still runs', () => {
    h.sessions = { wulver: own() }
    const out = html(true)
    expect(out).toContain(TITLE)
    expect(out).toContain('It keeps using your SUs while it runs. Give it back, or keep it and get a new node too?')
    expect(out).toContain('Keep n0042 too')
    expect(out).toContain('Give back n0042')
    expect(out).not.toContain('Looking at the queue')
  })

  it.each([
    ['no node', own({ node: '', job: '', owned: false })],
    ['a job of yours it only borrowed', own({ owned: false })],
    ['not connected', own({ connected: false })],
  ])('is not asked with %s: the window as before', (_, s) => {
    h.sessions = { wulver: s }
    expect(html(true)).not.toContain(TITLE)
    expect(html(true)).toContain('Looking at the queue')
  })

  it('is not asked by Get one (not a request for a new node)', () => {
    h.sessions = { wulver: own() }
    expect(html(false)).not.toContain(TITLE)
  })

  it('is the live node of the app only', () => {
    expect(ownLiveNode(own())).toEqual({ node: 'n0042', job: '812399' })
    expect(ownLiveNode(own({ owned: false }))).toBeNull()
    expect(ownLiveNode(undefined)).toBeNull()
  })
})

describe('its buttons', () => {
  const did: string[] = []
  const props = { node: 'n0042', onGive: () => did.push('give'), onKeep: () => did.push('keep'),
    onCancel: () => did.push('cancel'), onClose: () => did.push('close') }
  // ConfirmDialog draws EDialog with Cancel, Keep n0042 too and Give back n0042 along the bottom
  const dialog = () => ConfirmDialog((StillRunning(props) as El).props as Parameters<typeof ConfirmDialog>[0]) as El
  const buttons = () => ((dialog().props.actions as El).props.children as (El | false)[]).filter(isValidElement) as El[]
  const press = (i: number) => (buttons()[i].props.onClick as () => void)()

  beforeEach(() => { did.length = 0 })

  it('are Cancel, Keep and Give back, Give back the main one', () => {
    expect(buttons().map((b) => b.props.children)).toEqual(['Cancel', 'Keep n0042 too', 'Give back n0042'])
    expect(buttons()[2].props.kind).toBe('primary')
  })

  it('each does its own thing', () => {
    press(0)
    expect(did).toEqual(['close', 'cancel'])
    did.length = 0
    press(1)
    expect(did).toEqual(['close', 'keep'])
    did.length = 0
    press(2)
    expect(did).toEqual(['close', 'give'])
    did.length = 0
    ;(dialog().props.onClose as () => void)()  // the window's X, Escape
    expect(did).toEqual(['close', 'cancel'])
  })
})

describe('the request after it', () => {
  const live = { node: 'n0042', job: '812399' }

  it('Give back names that job; Keep only asks for a new node; no question, as before', () => {
    expect(freshArgs(true, live, 'give')).toEqual({ fresh: true, give_back: '812399' })
    expect(freshArgs(true, live, 'keep')).toEqual({ fresh: true })
    expect(freshArgs(true, null, null)).toEqual({ fresh: true })
    expect(freshArgs(false, null, null)).toEqual({})
  })

  it('is what Get node sends, and the toast follows it', () => {
    const go = dialogSource.slice(dialogSource.indexOf('async function go'), dialogSource.indexOf('async function keepWaiting'))
    expect(go).toContain("call('clusters.request_node', { cluster: c.id, profile, remember, ...freshArgs(fresh, running, choice) })")
    expect(go.indexOf('afterRequest(running, choice, toast)')).toBeGreaterThan(go.indexOf("'clusters.request_node'"))
  })

  it('Keep says where to end the node that keeps running', () => {
    const toast = vi.fn()
    afterRequest(live, 'keep', toast)
    expect(toast).toHaveBeenCalledWith('n0042 keeps running. You can end it on the Jobs page.')
    toast.mockClear()
    afterRequest(live, 'give', toast)
    afterRequest(null, null, toast)
    expect(toast).not.toHaveBeenCalled()
  })
})
