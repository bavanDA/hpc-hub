import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'

import phoneBar from '../../../../mobile/src/parts/code/FileBar.tsx?raw'
import phonePage from '../../../../mobile/src/screens/Code.tsx?raw'
import desktopPage from '../../pages/Code.tsx?raw'
import { testPage } from '../../testPage'
import desktopBar from './desktop/FileBar.tsx?raw'
import { FileBar } from './desktop/FileBar'
import type { OpenFile } from './store'
import { isSubmitting, submitOnce } from './submitting'

vi.mock('../app/platform', () => ({ inTauri: false, isMac: false }))
vi.mock('./store', () => ({ isDirty: () => false }))  // the real one loads the editor, which needs a browser
afterEach(() => vi.unstubAllGlobals())

const script = { cluster: 'wulver', path: '/p/run.sh' }

it('takes no second submit of a script until the first has its answer', async () => {
  let answer = () => {}
  const work = vi.fn(() => new Promise<void>((done) => { answer = done }))
  const first = submitOnce(script, work)
  await submitOnce({ ...script }, work)
  expect(work).toHaveBeenCalledTimes(1)
  const other = vi.fn(async () => {})
  await submitOnce({ ...script, path: '/p/other.sh' }, other)
  expect(other).toHaveBeenCalledTimes(1)
  answer()
  await first
  expect(isSubmitting(script)).toBe(false)
  await expect(submitOnce(script, async () => { throw new Error('no') })).rejects.toThrow('no')
  expect(isSubmitting(script)).toBe(false)
})

it('shows on the button that it goes on, and the button takes no press then', async () => {
  const page = testPage({ height: 600, isList: () => false, row: () => 0 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  const root = createRoot(page.body as unknown as Element)
  const none = () => {}
  const file = { ...script, key: 'k', name: 'run.sh', writable: true, text: '', saved: '' } as unknown as OpenFile
  await act(async () => root.render(createElement(FileBar, { file, slurm: true, following: false, asking: false, badge: 0,
    selection: { from: 0, to: 0, count: 0 }, md: null, onMd: none, onExplain: none, onSubmit: none, onFollow: none,
    onReload: none, onFind: none, onAsk: none, onSave: none, onBrowse: none, onDownload: none })))
  const said = () => page.body.textContent
  expect(said()).toContain('Submit job')
  let answer = () => {}
  await act(async () => { void submitOnce(script, () => new Promise<void>((done) => { answer = done })) })
  expect(said()).toContain('Submitting…')
  await act(async () => answer())
  expect(said()).toContain('Submit job')
  await act(async () => root.unmount())
})

it('is what both apps submit with', () => {
  for (const code of [desktopPage, phonePage]) expect(code).toMatch(/submitOnce\(file, async \(\) => \{[^]*?'jobs\.submit'/)
  for (const bar of [desktopBar, phoneBar]) expect(bar).toMatch(/disabled=\{submitting\} onClick=\{onSubmit\}/)
})
