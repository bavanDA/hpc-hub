// "See the last copy" on the real page, with a stand-in backend: it shows how the last copy ended, also after a check
// that was stopped, a copy that failed, another trial run and a restart of the app.
import { act as reactAct } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { testPage, type PageElement } from '../../testPage'
import { plan, result as RESULT, summary } from '../../demo/backup_data'
import './BackupFlow'

vi.resetModules()  // the first load above is slow; each test still gets the code anew, as a restarted app does

type Calls = { method: string; args: Record<string, unknown> }[]
const h = vi.hoisted(() => ({ calls: [] as { method: string; args: Record<string, unknown> }[],
  answers: {} as Record<string, (args: Record<string, unknown>) => unknown>, told: [] as string[][],
  params: {} as Record<string, string> }))
vi.mock('../../rpc', () => ({ on: () => () => {}, call: vi.fn(async (method: string, args: Record<string, unknown>) => {
  h.calls.push({ method, args })
  const answer = h.answers[method]
  if (!answer) throw new Error(`no answer for ${method}`)
  return answer(args)
}) }))
vi.mock('../../nav', () => ({ useGo: () => () => {}, usePageParams: () => h.params }))
vi.mock('../clusters/store', () => ({ useClusters: () => ({ clusters: [], sessions: {} }) }))
vi.mock('../app/notify', () => ({ notify: async (...told: string[]) => { h.told.push(told) } }))

const OLD = '20261220-100000-aaaa'
const NEW = '20261222-100000-bbbb'
const WHY = 'The copy stopped. rsync said: No space left on device (28)'
const progress = (state: string, detail = '', again = true) => ({ state, detail, again, done_bytes: 0, total_bytes: 9,
  files_done: 0, files_total: 9, eta_s: 0, resubmits: 0 })
const none = { ...RESULT, copied_files: 0, bytes: 0, verified: '', mismatches: 0, busy: [], failed: [], notes_path: '' }
const good = { ...RESULT, copied_files: 8, mismatches: 0, busy: [], busy_count: 0, failed: [], failed_count: 0 }
const last = (state: 'done' | 'failed', over = {}) => ({ copy_id: OLD, started: 0, ended: 1_798_000_000, running: false,
  horizon: 30, everything: true,
  progress: progress(state, state === 'failed' ? WHY : ''), result: state === 'failed' ? none : good, ...over })

let page: ReturnType<typeof testPage>
let roots: Root[]
let scans: { id: string; state: string }[]
beforeEach(() => {
  vi.useFakeTimers()
  page = testPage({ height: 600, isList: () => false, row: () => 40 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  roots = []
  h.calls.length = h.told.length = 0
  h.params = {}
  scans = [{ id: OLD, state: 'done' }]
  h.answers = {
    'backup.policy': () => ({ scratch: '/s', destinations: [], purge: { days: 30 } }),
    'backup.reminders': () => ({ enabled: false, days: [1], time: '03:00', horizon_days: 14 }),
    'backup.scans': () => scans.map((s) => ({ ...s, cluster: 'c', horizon: 14, detail: '', progress: {}, partial: false })),
    'backup.scan': () => { scans = [{ id: NEW, state: 'scanning' }, ...scans]; return { id: NEW, job_id: '1' } },
    'backup.cancel': () => { scans = scans.map((s) => s.id === NEW ? { ...s, state: 'cancelled' } : s); return {} },
    'backup.summary': ({ id }) => ({ ...summary, id }),
    'backup.plan': ({ id }) => ({ ...plan, scan_id: id, exact: false }),
    'backup.dry_run': () => ({ job_id: '2' }),
    'backup.start': ({ id }) => ({ copy_id: id, job_id: '3' }),
    'backup.progress': () => progress('trying'),
    'backup.result': () => none,
    'backup.last_copy': () => ({}),
  }
})
afterEach(async () => {
  await reactAct(async () => { for (const r of roots) r.unmount() })
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.resetModules()
})

const act = async (fn: () => unknown) => {
  await reactAct(async () => { await fn() })
  await reactAct(async () => { await vi.advanceTimersByTimeAsync(20) })
}
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))
const props = (e: PageElement) =>
  Object.entries(e).find(([k]) => k.startsWith('__reactProps'))![1] as { onClick: () => void; disabled?: boolean }

async function open() {
  const { BackupFlow } = await import('./BackupFlow')
  const host = (page.page.document as unknown as { createElement: (n: string) => PageElement }).createElement('div')
  page.body.appendChild(host)
  const root = createRoot(host as unknown as HTMLElement)
  roots.push(root)
  await act(() => root.render(<BackupFlow id="c" name="Wulver" />))
  const button = (words: string) => host.querySelectorAll('button').find((b) => b.textContent.includes(words))
  return { text: () => host.textContent, button,
    click: async (words: string) => {
      expect(button(words), `${words} in: ${host.textContent}`).toBeTruthy()
      await act(() => props(button(words)!).onClick())
    },
    leave: () => act(() => { root.unmount(); roots.splice(roots.indexOf(root), 1); host.parentNode?.removeChild(host) }) }
}
describe('Stop during a check', () => {
  it('that the check does not hear says so and stays there, until it ends', async () => {
    const stop = h.answers['backup.cancel']
    h.answers['backup.cancel'] = () => { throw new Error('The scan still runs.') }
    const p = await open()
    await p.click('Check my scratch')
    await p.click('Stop')
    expect(p.text()).toContain('The scan still runs.')
    expect(p.button('Stop')).toBeTruthy()
    h.answers['backup.cancel'] = stop
    await p.click('Stop')
    expect(p.button('Check my scratch')).toBeTruthy()
  })
})
const asked = (method: string) => (h.calls as Calls).filter((c) => c.method === method).map((c) => c.args)
const SEE = 'See the last copy'

describe('See the last copy', () => {
  it('is not there without a copy', async () => {
    expect((await open()).button(SEE)).toBeUndefined()
  })
  it('shows the copy with its time, after the app started anew', async () => {
    h.answers['backup.last_copy'] = () => last('done')
    const p = await open()
    expect(p.button(SEE)!.textContent).toMatch(/2026|2027/)
    await p.click(SEE)
    expect(p.text()).toContain('Done. 8 files are safe in project.')
    expect(p.text()).toContain('This copy ended ')
  })
  it('still shows the real one after a new check was started and stopped', async () => {
    h.answers['backup.last_copy'] = () => last('done')
    const p = await open()
    await p.click('Check my scratch')
    await p.click('Stop')
    await p.click(SEE)
    expect(p.text()).toContain('Done. 8 files are safe in project.')
    expect(p.text()).not.toContain('did not finish')
  })
  it('shows one that failed, with why, after the app started anew', async () => {
    h.answers['backup.last_copy'] = () => last('failed')
    const p = await open()
    expect(p.text()).toContain('Your backup did not finish')  // on the first page already
    await p.click(SEE)
    expect(p.text()).toContain('Copy again before you delete anything in scratch.')
    expect(p.text()).toContain(WHY)
  })
  it('warns when nobody can say how the last copy ended', async () => {
    h.answers['backup.last_copy'] = () => { throw new Error('The connection broke.') }
    const p = await open()
    expect(p.text()).toContain('do not delete anything in scratch yet. The connection broke.')
  })
  it('says of a copy that has not ended that nothing may be deleted yet, and opens its progress', async () => {
    h.answers['backup.last_copy'] = () => last('done', { started: 1_798_000_000, ended: 0, running: true,
      progress: progress('copying'), result: none })
    h.answers['backup.progress'] = () => progress('copying', '4 GB done')
    const p = await open()
    expect(p.text()).toContain('Not ended yet. Do not delete anything in scratch.')
    expect(p.text()).not.toMatch(/is done|safe in project/)
    await p.click(SEE)
    expect(p.text()).toContain('4 GB done')
    expect(p.text()).toContain('Do not delete anything in scratch until this copy has ended.')
    h.answers['backup.progress'] = () => progress('done')
    h.answers['backup.result'] = () => good
    await wait(3000)
    expect(p.text()).toContain('Done. 8 files are safe in project.')
    expect(h.told).toHaveLength(1)
  })
  it.each([['failed', 'Your backup did not finish'], ['cancelled', 'Your backup was stopped']])(
    'says of one that was cut off (%s) to copy again first', async (state, title) => {
      h.answers['backup.last_copy'] = () => last('failed', { started: 1_798_000_000, ended: 0,
        progress: progress(state, 'Why.') })
      const p = await open()
      expect(p.text()).toContain(title)
      await p.click(SEE)
      expect(p.text()).toContain(title)
      expect(p.text()).toContain('This copy started ')
      expect(p.text()).toContain('Copy again before you delete anything in scratch.')
    })
  it('stays as it was after a look at another page, whatever a trial run did to the job files since', async () => {
    h.answers['backup.last_copy'] = () => last('done')
    const p = await open()
    await p.click(SEE)
    await p.leave()
    h.answers['backup.progress'] = () => progress('tried')
    expect((await open()).text()).toContain('Done. 8 files are safe in project.')
  })
  it('copies again from the check it was of, with what that plan covered', async () => {
    scans = [{ id: NEW, state: 'cancelled' }, { id: OLD, state: 'done' }]
    h.answers['backup.last_copy'] = () => last('failed')
    const p = await open()
    await p.click(SEE)
    await p.leave()
    const again = await open()
    h.calls.length = 0
    await again.click('Copy again')
    await wait(3000)
    expect(asked('backup.dry_run')).toEqual([{ cluster: 'c', id: OLD }])
    await again.leave()
    await open()
    expect(asked('backup.plan').at(-1)).toMatchObject({ id: OLD, horizon_days: 30, scope: 'everything' })
  })
  it('offers a new check, not another copy, when scratch no longer has the files', async () => {
    h.answers['backup.last_copy'] = () => last('failed', { progress: progress('failed', 'Names: a.csv.', false) })
    const p = await open()
    await p.click(SEE)
    expect(p.button('Copy again')).toBeUndefined()
    expect(p.text()).toContain('Look at what is in project before you delete anything in scratch.Names: a.csv.')
    await p.click('Check scratch again')
    expect(asked('backup.scan')).toHaveLength(1)
    await p.click('Stop')
    expect(p.button(SEE)).toBeTruthy()
  })
})

describe('a weekly check that ran since', () => {
  const CHECK = 'See the last check'
  it('is the last check of the first step, which says when it is not whole', async () => {
    const p = await open()
    await p.leave()
    scans = [{ id: NEW, state: 'done' }, ...scans]
    h.answers['backup.scans'] = () => scans.map((s) => ({ ...s, cluster: 'c', horizon: 14, progress: {},
      partial: s.id === NEW, detail: s.id === NEW ? 'The check did not see all of scratch' : 'Done' }))
    const again = await open()
    expect(again.button(CHECK)!.textContent).toContain('The check did not see all of scratch')
    await again.click(CHECK)
    expect(asked('backup.summary').at(-1)).toMatchObject({ id: NEW })
  })
  it('that did not finish leaves the one before it to see', async () => {
    scans = [{ id: NEW, state: 'failed' }, ...scans]
    await (await open()).click(CHECK)
    expect(asked('backup.summary').at(-1)).toMatchObject({ id: OLD })
  })
  it('is what a notice about it opens, whatever check was looked at before', async () => {
    const p = await open()
    await p.click(CHECK)
    await p.leave()
    scans = [{ id: NEW, state: 'done' }, ...scans]
    h.params = { step: 'risk', scan: NEW }
    const again = await open()
    expect(asked('backup.summary').at(-1)).toMatchObject({ id: NEW })
    expect(again.text()).toContain('files in scratch will be deleted')
  })
  it('does not take a copy that runs off the page', async () => {
    h.answers['backup.last_copy'] = () => last('failed', { running: true })
    h.answers['backup.progress'] = () => progress('copying')
    const p = await open()
    await p.click(SEE)
    await p.leave()
    scans = [{ id: NEW, state: 'done' }, ...scans]
    h.params = { step: 'risk', scan: NEW }
    expect((await open()).button('Stop')).toBeTruthy()
    expect(asked('backup.summary').filter((a) => a.id === NEW)).toEqual([])
  })
})

describe('a copy that ends while the page is open', () => {
  async function copying() {
    h.answers['backup.last_copy'] = () => last('failed')
    const p = await open()
    await p.click(SEE)
    h.answers['backup.plan'] = ({ id }) => ({ ...plan, scan_id: id, exact: true, space: { ...plan.space, fits: true } })
    h.answers['backup.progress'] = () => progress('tried')
    await p.click('Copy again')
    await wait(3000)
    h.answers['backup.progress'] = () => progress('copying')
    const copy = p.button('Copy ')!
    await act(() => props(copy).onClick())
    expect(asked('backup.start')).toHaveLength(1)
    return p
  }
  it('is shown and told once', async () => {
    const p = await copying()
    h.answers['backup.progress'] = () => progress('done')
    h.answers['backup.result'] = () => good
    await wait(3000)
    expect(p.text()).toContain('Done. 8 files are safe in project.')
    expect(h.told.map((t) => t[0])).toEqual(['Your backup is done'])
  })
  it('keeps what its plan covered when the page is left while it runs', async () => {
    const p = await copying()
    await p.leave()
    h.answers['backup.progress'] = () => progress('failed', WHY)
    h.answers['backup.plan'] = ({ id }) => ({ ...plan, scan_id: id, exact: false })
    const again = await open()
    await wait(3000)
    h.calls.length = 0
    await again.click('Copy again')
    await again.leave()
    await open()
    expect(asked('backup.plan').at(-1)).toMatchObject({ horizon_days: 30, scope: 'everything' })
  })
  it('gets its result later when it could not be read at once', async () => {
    const p = await copying()
    h.answers['backup.progress'] = () => progress('done')
    let down = true
    h.answers['backup.result'] = () => { if (down) throw new Error('the connection broke'); return good }
    await wait(3000)
    expect(p.text()).toContain('Could not read how your backup ended')
    expect(p.button('Copy again')).toBeTruthy()
    down = false
    await p.leave()
    expect((await open()).text()).toContain('Done. 8 files are safe in project.')
  })
})
