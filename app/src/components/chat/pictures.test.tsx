import { act, createElement as h } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { testPage, type PageElement } from '../../testPage'

const call = vi.hoisted(() => vi.fn())
vi.mock('../../rpc', () => ({ call, on: () => () => {} }))
import { ReplyPicture } from './pictures'

let page: ReturnType<typeof testPage>
beforeEach(() => {
  page = testPage({ height: 600, isList: () => false, row: () => 20 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
})
afterEach(() => vi.unstubAllGlobals())

async function shown(cluster: string) {
  const el = (page.page.document as unknown as { createElement: (n: string) => PageElement }).createElement('div')
  page.body.appendChild(el)
  const root = createRoot(el as unknown as HTMLElement)
  await act(async () => { root.render(h(ReplyPicture, { cluster, path: '/home/jdoe/loss.png', alt: 'loss' })) })
  const src = el.querySelectorAll('img')[0]?.getAttribute('src')
  await act(async () => root.unmount())
  return src
}

it("a reply's picture is its own cluster's, and the file as it is now", async () => {
  let n = 0
  call.mockImplementation((_m: string, p: { cluster: string }) => Promise.resolve({ kind: 'image', mime: 'image/png', data: `${p.cluster}${++n}` }))
  expect(await shown('wulver')).toContain('wulver1')
  expect(await shown('delta')).toContain('delta2')
  expect(await shown('wulver')).toContain('wulver3')
})
