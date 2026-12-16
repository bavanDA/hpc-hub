// Reset… in a cluster's ⋮ (2026-12-16, the owner): asked first, then clusters.reset; none for a server you added,
// which has Remove server instead.
import { isValidElement, type ReactElement, type ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import card from '../ClusterCard.tsx?raw'
import type { Cluster } from '../../types/clusters'
import { ConfirmDialog } from '../e/ConfirmDialog'

const h = vi.hoisted(() => ({ calls: [] as [string, unknown][], answer: null as unknown, fail: '', put: [] as unknown[] }))
vi.mock('../../rpc', () => ({
  call: async (method: string, params: unknown) => {
    h.calls.push([method, params])
    if (h.fail) throw new Error(h.fail)
    return h.answer
  },
  on: () => () => {},
}))
vi.mock('./store', () => ({ putCluster: (c: unknown) => h.put.push(c) }))
vi.mock('../ui/OnTop', () => ({ OnTop: ({ children }: { children: ReactNode }) => children }))

const { resetCluster, resetItems } = await import('./reset')
const { ResetDialog } = await import('./ResetDialog')

type El = ReactElement<Record<string, unknown>>
const WULVER = { id: 'wulver', name: 'Wulver (Example)', short: 'Wulver' } as unknown as Cluster
const SERVER = { id: 'srv-lab-server', name: 'Lab server', kind: 'server' } as unknown as Cluster

function words(node: unknown): string[] {
  if (typeof node === 'string' || typeof node === 'number') return [String(node)]
  if (Array.isArray(node)) return node.flatMap(words)
  if (!isValidElement(node)) return []
  return words((node as El).props.children)
}

beforeEach(() => { h.calls = []; h.answer = null; h.fail = ''; h.put = [] })

describe('the menu item', () => {
  it('is Reset… on a cluster, red, and opens the question', () => {
    const pick = vi.fn()
    const [item, ...rest] = resetItems(WULVER, pick)
    expect(rest).toEqual([])
    expect(item.label).toBe('Reset…')
    expect(item.danger).toBe(true)
    item.onClick()
    expect(pick).toHaveBeenCalledOnce()
  })

  it('is not there for a server you added', () => {
    expect(resetItems(SERVER, () => {})).toEqual([])
  })

  it('sits in the card\'s ⋮, and its question calls the reset', () => {
    expect(card).toContain("resetItems(c, () => setOpen('reset'))")
    expect(card).toContain("{open === 'reset' && <ResetDialog cluster={c} onClose={close} onReset={() => void resetCluster(c, toast)} />}")
  })
})

describe('the question', () => {
  const did: string[] = []
  const props = { cluster: WULVER, onReset: () => did.push('reset'), onClose: () => did.push('close') }
  const dialog = () => ConfirmDialog((ResetDialog(props) as El).props as Parameters<typeof ConfirmDialog>[0]) as El
  const buttons = () => ((dialog().props.actions as El).props.children as (El | false)[]).filter(isValidElement) as El[]

  beforeEach(() => { did.length = 0 })

  it('says what happens and what stays', () => {
    expect(dialog().props.title).toBe('Reset Wulver?')
    const text = words(dialog().props.children).join(' ')
    expect(text).toContain('HPC Hub disconnects. Your jobs and nodes keep running.')
    expect(text).toContain('It forgets your saved username and password for Wulver.')
    expect(text).toContain('The settings go back to the ones HPC Hub comes with.')
    expect(text).toContain('Nothing changes on the cluster, in ~/.ssh or on your other clusters.')
  })

  it('Keep it does nothing; Reset resets', () => {
    expect(buttons().map((b) => b.props.children)).toEqual(['Keep it', 'Reset'])
    expect(buttons()[1].props.kind).toBe('danger')
    ;(buttons()[0].props.onClick as () => void)()
    expect(did).toEqual(['close'])
    did.length = 0
    ;(buttons()[1].props.onClick as () => void)()
    expect(did).toEqual(['close', 'reset'])
  })
})

describe('the reset', () => {
  it('asks the backend, puts the settings it answers on the card and says so', async () => {
    h.answer = { ...WULVER, port: 22 }
    const say = vi.fn()
    await resetCluster(WULVER, say)
    expect(h.calls).toEqual([['clusters.reset', { cluster: 'wulver' }]])
    expect(h.put).toEqual([{ ...WULVER, port: 22 }])
    expect(say).toHaveBeenCalledWith('Wulver reset')
  })

  it('says why when it fails, and changes nothing on the card', async () => {
    h.fail = 'Wulver took too long to disconnect, so nothing was reset. Try again.'
    const say = vi.fn()
    await resetCluster(WULVER, say)
    expect(h.put).toEqual([])
    expect(say).toHaveBeenCalledWith(h.fail)
  })
})
