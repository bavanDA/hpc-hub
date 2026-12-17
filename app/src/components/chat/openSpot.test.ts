// 2026-11-29 reports: clicking a path in the agent's reply opens it in Code; only then is the cluster asked
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { call } from '../../rpc'
import { matchFoundFile, openSpot } from './openSpot'

vi.mock('../../rpc', () => ({ call: vi.fn() }))
const rpc = vi.mocked(call)

describe('a clicked path opens in Code', () => {
  const go = vi.fn(), say = vi.fn()
  beforeEach(() => { rpc.mockReset(); go.mockReset(); say.mockReset() })

  it('a file opens in a tab on the same cluster, at its line', async () => {
    rpc.mockResolvedValueOnce([{ path: '/home/jdoe/survey/src/app.py', exists: true }])
    await openSpot('n0042', '/home/jdoe/survey', { path: 'src/app.py', line: 12 }, go, say)
    expect(rpc).toHaveBeenCalledWith('code.stat', { cluster: 'n0042', paths: ['/home/jdoe/survey/src/app.py'] })
    expect(go).toHaveBeenCalledWith('code', { cluster: 'n0042', path: '/home/jdoe/survey/src/app.py', line: '12' })
    expect(say).not.toHaveBeenCalled()
  })

  it('a folder opens as the file tree', async () => {
    rpc.mockResolvedValueOnce([{ path: '/project/lab/jdoe', exists: false }]).mockResolvedValueOnce({ entries: [] })
    await openSpot('n0042', '', { path: '/project/lab/jdoe' }, go, say)
    expect(rpc).toHaveBeenLastCalledWith('files.list', { cluster: 'n0042', path: '/project/lab/jdoe' })
    expect(go).toHaveBeenCalledWith('code', { cluster: 'n0042', folder: '/project/lab/jdoe' })
  })

  it('nothing there: a short note, and Code stays closed', async () => {
    rpc.mockResolvedValueOnce([{ path: '~/gone.txt', exists: false }]).mockRejectedValueOnce(new Error('No such file'))
    await openSpot('n0042', '', { path: '~/gone.txt' }, go, say)
    expect(say).toHaveBeenCalledWith('No file or folder at ~/gone.txt')
    expect(go).not.toHaveBeenCalled()
  })

  it('a cluster that is not connected says so', async () => {
    rpc.mockRejectedValueOnce(new Error('Connect to Wulver first'))
    await openSpot('n0042', '', { path: '~/a.py' }, go, say)
    expect(say).toHaveBeenCalledWith('Connect to Wulver first')
    expect(go).not.toHaveBeenCalled()
  })
})

// 2026-12-13 owner: a path to a page an agent wrote shows first (Terminal tabs always, chat replies for pages,
// Markdown, PDFs and pictures), with Open in Code there
describe('a clicked path can show in the file viewer instead', () => {
  const go = vi.fn(), say = vi.fn(), view = vi.fn()
  beforeEach(() => { rpc.mockReset(); go.mockReset(); say.mockReset(); view.mockReset() })

  it('a file shows in the viewer, by its whole path on that cluster, and Code stays closed', async () => {
    rpc.mockResolvedValueOnce([{ path: '/home/jdoe/proj/notes/report.html', exists: true }])
    await openSpot('wulver', '/home/jdoe/proj', { path: 'notes/report.html' }, go, say, view)
    expect(rpc).toHaveBeenCalledWith('code.stat', { cluster: 'wulver', paths: ['/home/jdoe/proj/notes/report.html'] })
    expect(view).toHaveBeenCalledWith('/home/jdoe/proj/notes/report.html')
    expect(go).not.toHaveBeenCalled()
  })

  it('~/ is worked out first: the viewer reads the path as it is', async () => {
    rpc.mockResolvedValueOnce([{ path: '~/notes/report.html', exists: true }]).mockResolvedValueOnce('/home/jdoe/notes/report.html')
    await openSpot('wulver', '', { path: '~/notes/report.html' }, go, say, view)
    expect(rpc).toHaveBeenLastCalledWith('files.real_path', { cluster: 'wulver', path: '~/notes/report.html' })
    expect(view).toHaveBeenCalledWith('/home/jdoe/notes/report.html')
  })

  it('a folder still opens as the tree in Code', async () => {
    rpc.mockResolvedValueOnce([{ path: '/home/jdoe/proj', exists: false }]).mockResolvedValueOnce({ entries: [] })
    await openSpot('wulver', '', { path: '/home/jdoe/proj' }, go, say, view)
    expect(view).not.toHaveBeenCalled()
    expect(go).toHaveBeenCalledWith('code', { cluster: 'wulver', folder: '/home/jdoe/proj' })
  })
})

describe('relative file names that live in a subfolder of cwd', () => {
  const go = vi.fn(), say = vi.fn()
  beforeEach(() => { rpc.mockReset(); go.mockReset(); say.mockReset() })

  it('matches the shallowest exact path suffix, ignoring partial name matches', () => {
    expect(matchFoundFile([
      { path: '/proj/domain.tex', name: 'domain.tex' },
      { path: '/proj/old/v1/main.tex', name: 'main.tex' },
      { path: '/proj/paper/main.tex', name: 'main.tex' },
    ], 'main.tex')).toBe('/proj/paper/main.tex')
  })

  it('searches under cwd when a clicked relative path like main.tex is not at the root', async () => {
    rpc
      .mockResolvedValueOnce([{ path: '/home/jdoe/thesis/main.tex', exists: false }])
      .mockRejectedValueOnce(new Error('No such file'))
      .mockResolvedValueOnce([{ path: '/home/jdoe/thesis/paper/main.tex', name: 'main.tex' }])
    await openSpot('yale', '/home/jdoe/thesis', { path: 'main.tex', line: 5 }, go, say)
    expect(rpc).toHaveBeenLastCalledWith('code.find_files', { cluster: 'yale', root: '/home/jdoe/thesis', query: 'main.tex' })
    expect(go).toHaveBeenCalledWith('code', { cluster: 'yale', path: '/home/jdoe/thesis/paper/main.tex', line: '5' })
    expect(say).not.toHaveBeenCalled()
  })

  it('reports nothing found when no file under cwd matches', async () => {
    rpc
      .mockResolvedValueOnce([{ path: '/home/jdoe/thesis/main.tex', exists: false }])
      .mockRejectedValueOnce(new Error('No such file'))
      .mockResolvedValueOnce([{ path: '/home/jdoe/thesis/domain.tex', name: 'domain.tex' }])
    await openSpot('yale', '/home/jdoe/thesis', { path: 'main.tex' }, go, say)
    expect(say).toHaveBeenCalledWith('No file or folder at /home/jdoe/thesis/main.tex')
    expect(go).not.toHaveBeenCalled()
  })
})
