// 2026-12-04 owner: "when the app get update, it won't open auto". After installing, the window's own restart
// (restart_app: on Linux the new copy starts once this one has quit); Tauri's in an older window without it.
import { beforeEach, describe, expect, it, vi } from 'vitest'

const h = vi.hoisted(() => ({ invoke: vi.fn(), relaunch: vi.fn(async () => {}), install: vi.fn(async () => {}),
  keep: vi.fn(async () => true), download: vi.fn(async () => {}) }))
vi.mock('@tauri-apps/api/core', () => ({ invoke: h.invoke }))
vi.mock('@tauri-apps/plugin-process', () => ({ relaunch: h.relaunch }))
vi.mock('@tauri-apps/plugin-updater', () => ({ Update: class {},
  check: async () => ({ version: '99.0.0', body: '', download: h.download, install: h.install, close: async () => {} }) }))
vi.mock('../../rpc', () => ({ on: () => () => {}, call: vi.fn(async () => ({ beta_updates: false, offered: null })) }))
vi.mock('../latex/kept', () => ({ keepLast: h.keep }))
vi.mock('./platform', () => ({ inTauri: true }))

import { t } from '../../i18n'
import { restartApp } from './updates'

beforeEach(() => { vi.clearAllMocks(); h.invoke.mockReset(); h.keep.mockResolvedValue(true) })

describe('restartApp', () => {
  it('asks the window to restart', async () => {
    h.invoke.mockResolvedValue(undefined)
    await restartApp()
    expect(h.invoke).toHaveBeenCalledWith('restart_app')
    expect(h.relaunch).not.toHaveBeenCalled()
  })
  it("a window without it: Tauri's restart", async () => {
    h.invoke.mockRejectedValue(new Error('command restart_app not found'))
    await restartApp()
    expect(h.relaunch).toHaveBeenCalled()
  })
  it('keeps what you typed first, and restarts also when that fails', async () => {
    h.keep.mockImplementation(async () => { expect(h.invoke).not.toHaveBeenCalled(); return false })
    await restartApp()
    expect([h.keep.mock.calls.length, h.invoke.mock.calls]).toEqual([1, [['restart_app']]])
  })
})

describe('an update', () => {
  let checkUpdates: typeof import('./updates').checkUpdates, getUpdate: typeof import('./updates').getUpdate,
    installUpdate: typeof import('./updates').installUpdate
  beforeEach(async () => {  // each from the start: an update that was installed stays "installing"
    vi.resetModules()
    ;({ checkUpdates, getUpdate, installUpdate } = await import('./updates'))
  })
  it('does not install while the restart would lose what you typed, and does once it is kept', async () => {
    await checkUpdates()
    h.keep.mockResolvedValue(false)
    await installUpdate()
    expect(getUpdate()).toMatchObject({ kind: 'error', version: '99.0.0',
      text: t('app.update.notInstalled', { app: 'HPC Hub', error: t('app.update.notKept', { app: 'HPC Hub' }) }) })
    expect([h.install.mock.calls.length, h.invoke.mock.calls]).toEqual([0, []])  // the backend still runs
    h.keep.mockResolvedValue(true)
    await installUpdate()  // Retry
    expect([h.install.mock.calls.length, h.invoke.mock.calls]).toEqual([1, [['update_ready'], ['restart_app']]])
  })
  it('looks before the download too, so Retry downloads nothing it cannot install', async () => {
    await checkUpdates()
    h.keep.mockResolvedValue(false)
    const [first, twice] = [installUpdate(), installUpdate()]  // pressed twice while it looks
    expect(getUpdate().kind).toBe('downloading')
    await Promise.all([first, twice])
    await installUpdate()
    expect([getUpdate().kind, h.download.mock.calls.length, h.keep.mock.calls.length]).toEqual(['error', 0, 2])
  })
  it('looks again after the download, for what you typed meanwhile', async () => {
    await checkUpdates()
    h.keep.mockResolvedValueOnce(true).mockResolvedValue(false)
    await installUpdate()
    expect([getUpdate().kind, h.download.mock.calls.length, h.install.mock.calls.length]).toEqual(['error', 1, 0])
  })
  it('says the way out when the text cannot be saved either: its cluster is gone', () => {
    expect(t('app.update.notKept', { app: 'HPC Hub' })).toMatch(/can't save it.*copy the text.*quit.*open.*update/i)
  })
})
