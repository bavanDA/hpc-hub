// The saved user name comes from the keyring, which can be slow: what you typed meanwhile stays.
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'

const backend = vi.hoisted(() => {
  const g = globalThis as { window?: unknown; location?: unknown }
  g.window ??= globalThis
  g.location ??= { search: '' }
  return { answer: (_: unknown) => {} }
})
vi.mock('../../rpc', () => ({
  on: () => () => {}, call: () => new Promise((resolve) => { backend.answer = resolve }),
}))

import { testPage, type PageElement } from '../../testPage'
import { useLogin, type Login } from './useLogin'

afterEach(() => { vi.unstubAllGlobals() })

async function drawn(check: (login: () => Login) => Promise<void>) {
  const page = testPage({ height: 600, isList: () => false, row: () => 0 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  vi.stubGlobal('location', { search: '' })
  const host = (page.page.document as unknown as { createElement: (n: string) => PageElement }).createElement('div')
  const root = createRoot(host as unknown as HTMLElement)
  let now: Login | undefined
  function Form() { now = useLogin('wulver'); return null }
  await act(async () => root.render(<Form />))
  await check(() => now!)
  await act(async () => root.unmount())
}
const saved = (username: string) => act(async () => backend.answer({ ssh: { username, password: false } }))

it('keeps what you typed before the saved name came', () => drawn(async (login) => {
  await act(async () => login().setUser('j'))
  await saved('')
  expect(login().user).toBe('j')
}))

it('shows the saved name when you typed nothing', () => drawn(async (login) => {
  await saved('ab123')
  expect(login().user).toBe('ab123')
}))
