// The Microsoft Store build (docs/microsoft-store.md): the Store installs every update, so the app never looks for
// one, never installs one and takes no quick fix. The normal build keeps looking, as before.
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const h = vi.hoisted(() => ({
  invoke: vi.fn(), call: vi.fn(), check: vi.fn(async () => null),
}))
vi.mock('@tauri-apps/api/core', () => ({ invoke: h.invoke }))
vi.mock('@tauri-apps/plugin-updater', () => ({ check: h.check, Update: class {} }))
vi.mock('../../rpc', () => ({ call: h.call }))
vi.mock('./platform', () => ({ inTauri: true, isMac: false }))
vi.mock('../../theme', () => ({ THEMES: [{ id: 'system' }] }))

import { en } from '../../i18n'
import prefs from './Preferences.tsx?raw'

/** A fresh copy of the modules, with the window answering store_build with store. */
async function fresh(store: boolean) {
  vi.resetModules()
  h.invoke.mockImplementation(async (cmd: string) => {
    if (cmd === 'store_build') return store
    if (cmd === 'check_beta_update') return null
    return undefined
  })
  h.call.mockImplementation(async (method: string) => {
    if (method === 'updates.quick_fix') return { version: '1.0.0', running: null, offered: null }
    if (method === 'preferences.get') return { beta_updates: true }
    if (method === 'app.version') return { version: '1.0.0', build: '0.9.0' }
    return null
  })
  const storeBuild = await import('./storeBuild')
  await storeBuild.storeReady
  return { storeBuild, updates: await import('./updates'), unfinished: await import('./unfinishedUpdate'),
    commands: await import('./menu/commands') }
}

const asked = () => [...h.invoke.mock.calls.map((c) => c[0]), ...h.call.mock.calls.map((c) => c[0])]

beforeEach(() => { h.invoke.mockReset(); h.call.mockReset(); h.check.mockClear() })
afterEach(() => { vi.useRealTimers() })

describe('the Store build', () => {
  it('knows it from the window', async () => {
    expect((await fresh(true)).storeBuild.storeBuild()).toBe(true)
    expect((await fresh(false)).storeBuild.storeBuild()).toBe(false)
  })

  it('never looks for an update or a quick fix', async () => {
    const { updates } = await fresh(true)
    expect(await updates.checkUpdates()).toEqual({ kind: 'idle' })
    await updates.reinstall()
    await updates.installUpdate()
    expect(h.check).not.toHaveBeenCalled()
    expect(asked()).toEqual(['store_build'])
  })

  it('starts no checks, then or later', async () => {
    vi.useFakeTimers()
    const { updates } = await fresh(true)
    updates.startUpdateChecks(() => {})
    await vi.advanceTimersByTimeAsync(24 * 3600_000)
    expect(h.check).not.toHaveBeenCalled()
    expect(asked()).toEqual(['store_build'])
  })

  it('has no Check for updates in the menu', async () => {
    const { commands } = await fresh(true)
    const ids = (rows: ReturnType<typeof commands.menuRows>): string[] =>
      rows.flatMap((r) => r.kind === 'item' ? [r.id, ...ids(r.sub ?? [])] : [])
    const c = { os: 'windows', page: 'clusters', sidebar: true, monitorBar: true, appearance: 'system',
      update: { kind: 'idle' }, papers: false, menuBar: true } as const
    expect(ids(commands.menuRows(c))).not.toContain('help.update')
    expect(ids(commands.menuRows(c))).toContain('help.about')
  })

  it('says to get an unfinished update again from the Store, with no Install again', async () => {
    const { unfinished } = await fresh(true)
    const note = await unfinished.unfinishedUpdate()
    expect(note).toBe(en.app.update.unfinishedStore.replace('{version}', '0.9.0'))
    expect(note).not.toContain('Install again')
    expect(unfinished.unfinishedNote({ version: '1.0.0' })).toBe(en.app.update.unfinishedOlderStore)
  })

  it('shows where updates come from in Settings, with no button', async () => {
    const { storeBuild } = await fresh(true)
    const { UpdateRow } = await import('./UpdateRow')
    storeBuild.pretendStore(true)
    const html = renderToStaticMarkup(createElement(UpdateRow, { onOpen: () => {} }))
    expect(html).toContain(en.app.update.fromStore)
    expect(html).not.toContain('<button')
  })

  it('has no Beta updates row', () => {
    expect(prefs).toContain("beta: () => storeBuild() ? [] : toggle('beta'")
  })
})

describe('the normal build', () => {
  it('still looks for updates, betas and quick fixes', async () => {
    const { updates } = await fresh(false)
    expect(await updates.checkUpdates()).toEqual({ kind: 'none' })
    expect(h.check).toHaveBeenCalled()
    expect(asked()).toEqual(expect.arrayContaining(['check_beta_update', 'updates.quick_fix']))
  })

  it('keeps Check for updates in the menu and Install again in the note', async () => {
    const { commands, unfinished } = await fresh(false)
    const c = { os: 'windows', page: 'clusters', sidebar: true, monitorBar: true, appearance: 'system',
      update: { kind: 'idle' }, papers: false, menuBar: true } as const
    expect(JSON.stringify(commands.menuRows(c))).toContain('"help.update"')
    expect(unfinished.unfinishedNote({ version: '1.0.0', build: '0.9.0' })).toContain('Install again')
  })

  it('pretends to be the Store build in a browser only with ?store=1', async () => {
    const src = (await import('./storeBuild.ts?raw')).default
    expect(src).toContain("!inTauri && new URLSearchParams(globalThis.location?.search).get('store') === '1'")
  })
})
