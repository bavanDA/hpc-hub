// The Jobs here box on each cluster of the Turbo window: on unless you turn it off; off, a line says the cluster stays
// in the run with no jobs. These tests run without a page: the row is read as HTML, and its box's change is called.
import { isValidElement, type ReactElement, type ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { PickRow } from '../../types/multirun'
import { ClusterRow } from './RunClustersDialog'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))
vi.mock('../clusters/store', () => ({ useClusters: () => ({ clusters: [], sessions: {} }), clusterSnapshot: () => ({}) }))
vi.mock('../clusters/NotConnected', () => ({ NotConnected: () => null }))
vi.mock('../projects/FolderPicker', () => ({ FolderPicker: () => null }))

const row = (extra: Partial<PickRow> = {}): PickRow => ({
  id: 'yale', name: 'Yale', connected: true, here: true, use: true, rank: 1, folder: '/home/jdoe/proj', agent: 'claude',
  known: true, account: 'pi_jdoe', qos: 'normal', free_qos: [], partition: 'day',
  queues: [{ name: 'day', sizes: { '': [64, 990] } }],
  accounts: [{ name: 'pi_jdoe', qos: { day: ['normal'] }, default_qos: { day: 'normal' }, ended: '' }],
  su_cap: null, jobs: true, ...extra })

function drawn(r: PickRow, onChange: (fn: (r: PickRow) => PickRow) => void = () => {}) {
  return <ClusterRow r={r} boss first last cap="" onCap={() => {}} onChange={onChange} onMove={() => {}} onBrowse={() => {}} />
}

/** The box: the input with its aria-label, found in the row React would draw. */
function box(el: ReactNode): ReactElement<{ checked: boolean; onChange: (e: { target: { checked: boolean } }) => void }> {
  const found: ReactElement[] = []
  const walk = (n: ReactNode): void => {
    if (Array.isArray(n)) { n.forEach(walk); return }
    if (!isValidElement(n)) return
    const props = n.props as { 'aria-label'?: string; children?: ReactNode }
    if (n.type === 'input' && props['aria-label'] === 'Jobs here on Yale') found.push(n)
    walk(props.children)
  }
  const top = el as ReactElement<Parameters<typeof ClusterRow>[0]>
  walk(ClusterRow(top.props))
  expect(found).toHaveLength(1)
  return found[0] as ReturnType<typeof box>
}

describe('Jobs here in the Turbo window', () => {
  it('is a box on each cluster, on unless you turned it off', () => {
    const html = renderToStaticMarkup(drawn(row()))
    expect(html).toContain('Jobs here')
    expect(html).toContain('<input type="checkbox" class="size-4 accent-[var(--color-accent)]" aria-label="Jobs here on Yale" checked=""/>')
    expect(html).not.toContain('gets no jobs.</p>')
    expect(box(drawn(row())).props.checked).toBe(true)
    expect(box(drawn(row({ jobs: false }))).props.checked).toBe(false)
  })

  it('says what off means, with the agent and the project still there', () => {
    const html = renderToStaticMarkup(drawn(row({ jobs: false })))
    expect(html).toContain('>Yale stays in the run but gets no jobs.</p>')
    expect(html).toContain('title="Untick to keep Yale in the run with no jobs. It can still hold the project or run the agent."')
  })

  it('turns jobs off and on for that cluster only', () => {
    let changed: PickRow = row()
    const onChange = (fn: (r: PickRow) => PickRow) => { changed = fn(changed) }
    box(drawn(row(), onChange)).props.onChange({ target: { checked: false } })
    expect(changed).toEqual(row({ jobs: false }))
    box(drawn(changed, onChange)).props.onChange({ target: { checked: true } })
    expect(changed).toEqual(row())
  })
})
