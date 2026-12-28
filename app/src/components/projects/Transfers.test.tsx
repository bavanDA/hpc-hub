// The copies on the Projects page. A copy with Globus is done first and says up to 20 s later which links Globus
// left out, so one you cleared in between came back.
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { testPage, type PageElement } from '../../testPage'
import type { Transfer } from '../../types/projects'

const h = vi.hoisted(() => ({ event: (_: unknown) => {} }))
vi.mock('../../rpc', () => ({ call: vi.fn(), on: (name: string, fn: (d: unknown) => void) => {
  if (name === 'transfer') h.event = fn
  return () => {}
} }))

const { setCopies } = await import('./copies')
const { Transfers } = await import('./Transfers')

let host: PageElement
let root: Root
beforeEach(async () => {
  const page = testPage({ isList: () => false, height: 0, row: () => 0 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  host = (page.page.document as unknown as { createElement: (n: string) => PageElement }).createElement('div')
  page.body.appendChild(host)
  root = createRoot(host as unknown as HTMLElement)
  await act(async () => root.render(<Transfers />))
})
afterEach(async () => {
  await act(async () => { root.unmount(); setCopies([]) })
  vi.unstubAllGlobals()
})

const says = (id: string, status: string) => act(async () => h.event({ id, title: `${id} with Globus`, done: 4, total: 4,
  status, finished: true, error: '' } satisfies Transfer))
const clear = (id: string) => act(async () => {
  const row = host.querySelectorAll('div').find((e) => e.getAttribute('title') === `${id} with Globus`)!.parentElement!
  const button = row.querySelector('button')!
  expect(button.textContent).toBe('Clear')
  const props = Object.entries(button).find(([k]) => k.startsWith('__reactProps'))![1] as { onClick: () => void }
  props.onClick()
})

it('a cleared copy stays away when Globus says later what it left out', async () => {
  await says('project-a1', 'Done')
  await says('project-a2', 'Done')
  await clear('project-a1')
  await says('project-a1', 'Copied a1, but Globus leaves links out: now')
  await says('project-a2', 'Copied a2, but Globus leaves links out: now')
  expect(host.textContent).not.toContain('project-a1')
  expect(host.textContent).toContain('Copied a2, but Globus leaves links out: now')
})

it('a new copy shows after one was cleared', async () => {
  await says('project-b1', 'Done')
  await clear('project-b1')
  await says('project-b2', 'Done')
  expect(host.textContent).toContain('project-b2')
})
