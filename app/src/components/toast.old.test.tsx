// The message about old unsaved text, as it is on the page: at most three files by name, and it changes while it shows.
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'

vi.hoisted(() => {
  const g = globalThis as { window?: unknown; location?: unknown }
  g.window ??= globalThis
  g.location ??= { search: '' }
})
vi.mock('../rpc', () => ({ on: () => () => {}, call: async () => null }))

import { t } from '../i18n'
import { testPage, type PageElement } from '../testPage'
import { sayOld } from './code/draftNews'
import { ToastProvider } from './toast'

afterEach(() => { vi.unstubAllGlobals() })

it('names three files and counts the others, changes with them, and goes with the last one', async () => {
  const page = testPage({ height: 600, isList: () => false, row: () => 0 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  vi.stubGlobal('location', { search: '' })
  const host = (page.page.document as unknown as { createElement: (n: string) => PageElement }).createElement('div')
  page.body.appendChild(host)
  const root = createRoot(host as unknown as HTMLElement)
  await act(async () => root.render(<ToastProvider>{null}</ToastProvider>))
  const shown = async (files: string[]) => {
    await act(async () => { sayOld(files) })
    return host.textContent
  }
  expect(await shown(['a', 'b', 'c', 'd', 'e'])).toBe(t('latex.doc.oldMany', { files: 'a, b, c', n: 2 }))
  expect(await shown(['a', 'b', 'c'])).toBe(t('latex.doc.old', { files: 'a, b, c' }))
  expect(await shown(['c'])).toBe(t('latex.doc.old', { files: 'c' }))
  expect(await shown([])).toBe('')
  await act(async () => root.unmount())
})
