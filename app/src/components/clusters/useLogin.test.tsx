// The saved user name comes from the keyring, which can be slow: what you typed meanwhile stays.
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'

const backend = vi.hoisted(() => {
  const g = globalThis as { window?: unknown; location?: unknown }
  g.window ??= globalThis
  g.location ??= { search: '' }
  return { answers: {} as Record<string, (_: unknown) => void> }
})
vi.mock('../../rpc', () => ({
  on: () => () => {}, call: (_: string, { cluster }: { cluster: string }) => new Promise((done) => { backend.answers[cluster] = done }),
}))

import { testPage, type PageElement } from '../../testPage'
import { useLogin, type Login } from './useLogin'

afterEach(() => { vi.unstubAllGlobals() })

async function drawn(check: (login: () => Login, show: (cluster: string) => Promise<void>) => Promise<void>) {
  const page = testPage({ height: 600, isList: () => false, row: () => 0 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  vi.stubGlobal('location', { search: '' })
  const host = (page.page.document as unknown as { createElement: (n: string) => PageElement }).createElement('div')
  const root = createRoot(host as unknown as HTMLElement)
  let now: Login | undefined
  function Form({ cluster }: { cluster: string }) { now = useLogin(cluster); return null }
  const show = (cluster: string) => act(async () => root.render(<Form cluster={cluster} />))
  await show('wulver')
  await check(() => now!, show)
  await act(async () => root.unmount())
}
const saved = (username: string, cluster = 'wulver') => act(async () => backend.answers[cluster]({ ssh: { username, password: false } }))

it('keeps what you typed before the saved name came', () => drawn(async (login) => {
  await act(async () => login().setUser('j'))
  await saved('')
  expect(login().user).toBe('j')
}))

it('shows the saved name when you typed nothing', () => drawn(async (login) => {
  await saved('ab123')
  expect(login().user).toBe('ab123')
}))

it('takes the next cluster\'s saved name, and no late answer of the one before', () => drawn(async (login, show) => {
  await act(async () => login().setUser('j'))
  await show('yale')
  await saved('late', 'wulver')
  expect(login().user).toBe('j')
  await saved('cd456', 'yale')
  expect(login().user).toBe('cd456')
}))
