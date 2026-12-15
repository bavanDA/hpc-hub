// 2026-12-01, owner: the Code page's tree should work like Colab's Files pane ("I can easily go back folder like
// Colab ... and upload", "when I open a PDF, this place didn't change", "even if I right click I can apply copy or
// download or ...").
import { describe, expect, it, vi } from 'vitest'

import code from '../../../pages/Code.tsx?raw'
import type { Entry } from '../../../types/files'
import bar from './TreeBar.tsx?raw'
import tree from './Tree.tsx?raw'
import { crumbs, followRoot, manyMenu, opens, pick, treeMenu, unfold, upOne, type TreeActions } from './treeNav'

const f = (name: string): Entry => ({ name, kind: 'f', size: 1, mtime: 0 })
const d = (name: string): Entry => ({ name, kind: 'd', size: 4096, mtime: 0 })

describe('".." goes up one level', () => {
  it('to the folder the tree is in', () => {
    expect(upOne('/home/jdoe/projects/climate-model')).toBe('/home/jdoe/projects')
    expect(upOne('/home/jdoe/projects/')).toBe('/home/jdoe')
    expect(upOne('/home')).toBe('/')
  })
  it('not above /', () => {
    expect(upOne('/')).toBe(null)
    expect(upOne('')).toBe(null)
  })
})

describe('the path line over the tree', () => {
  const home = '/home/jdoe'
  it('starts at ~ under home', () => {
    expect(crumbs('/home/jdoe/projects/climate-model', home)).toEqual([
      { label: '~', path: '/home/jdoe' }, { label: 'projects', path: '/home/jdoe/projects' },
      { label: 'climate-model', path: '/home/jdoe/projects/climate-model' }])
    expect(crumbs('/home/jdoe', home)).toEqual([{ label: '~', path: '/home/jdoe' }])
  })
  it('starts at / anywhere else, or before home is known', () => {
    expect(crumbs('/scratch/jdoe', home)).toEqual([
      { label: '/', path: '/' }, { label: 'scratch', path: '/scratch' }, { label: 'jdoe', path: '/scratch/jdoe' }])
    expect(crumbs('/home', home)).toEqual([{ label: '/', path: '/' }, { label: 'home', path: '/home' }])
    expect(crumbs('/home/jdoe/data', '')).toHaveLength(4)
    expect(crumbs('/', home)).toEqual([{ label: '/', path: '/' }])
  })
  it('does not take a look-alike of home for home', () => {
    expect(crumbs('/home/jdoe2/x', home)[0]).toEqual({ label: '/', path: '/' })
  })
})

describe('the tree shows the file you open', () => {
  it('unfolds the folders between the tree and the file', () => {
    expect(unfold('/home/jdoe/projects/climate-model/src/model.py', '/home/jdoe'))
      .toEqual(['/home/jdoe/projects', '/home/jdoe/projects/climate-model', '/home/jdoe/projects/climate-model/src'])
    expect(unfold('/home/jdoe/paper_draft.pdf', '/home/jdoe')).toEqual([])
    expect(unfold('/home/jdoe/a/b.txt', '/home/jdoe/')).toEqual(['/home/jdoe/a'])
    expect(unfold('/etc/hosts', '/')).toEqual(['/etc'])
    expect(unfold('/home/jdoe/x.py', '/')).toEqual(['/home', '/home/jdoe'])
  })
  it('nothing for a file outside the tree, or the tree itself', () => {
    expect(unfold('/scratch/jdoe/out.log', '/home/jdoe')).toBe(null)
    expect(unfold('/home/jdoe2/x.py', '/home/jdoe')).toBe(null)
    expect(unfold('/home/jdoe', '/home/jdoe')).toBe(null)
    expect(unfold('/home/jdoe/x.py', '')).toBe(null)
  })
  it("keeps the tree's folder when the file is in it", () => {
    expect(followRoot('/home/jdoe/projects/x/run.slurm', '/home/jdoe/projects', ['/home/jdoe'])).toBe('/home/jdoe/projects')
  })
  it('moves to the closest folder you know that holds it, else to its own folder', () => {
    const known = ['/home/jdoe', '/home/jdoe/projects/climate-model', '']
    expect(followRoot('/home/jdoe/projects/climate-model/src/model.py', '/scratch/jdoe', known))
      .toBe('/home/jdoe/projects/climate-model')
    expect(followRoot('/home/jdoe/paper_draft.pdf', '/scratch/jdoe', known)).toBe('/home/jdoe')
    expect(followRoot('/scratch/jdoe/run1/slurm-1.out', '/home/jdoe', known)).toBe('/scratch/jdoe/run1')
    expect(followRoot('/home/jdoe/paper_draft.pdf', '', [])).toBe('/home/jdoe')
  })
  it('Code moves the tree; the tree unfolds, scrolls to the file and highlights it', () => {
    expect(code).toContain('moveRoot(followRoot(file.path, root, known))')
    expect(code).toContain('rememberFolder(cluster, path, false)')
    expect(tree).toContain('const dirs = path ? unfold(path, root) : null')
    expect(tree).toContain("row.scrollIntoView({ block: 'nearest' })")
    expect(tree).toContain("current === path ? 'bg-selected font-semibold'")
  })
})

describe('PDFs and pictures open on the Code page', () => {
  it('from the tree, not sent to Files, and not dimmed', () => {
    for (const n of ['paper_draft.pdf', 'loss_curve.png', 'fig.JPG', 'train.py', 'run.slurm', 'Makefile'])
      expect(opens(f(n))).toBe(true)
    for (const n of ['results.tar.gz', 'big_output.h5']) expect(opens(f(n))).toBe(false)
    expect(tree).toContain("${!folder && !opens(e) ? 'text-dim' : ''}")
  })
})

describe("the tree's toolbar", () => {
  it('has Upload, New folder, Refresh and a hidden files eye that says when it is on', () => {
    for (const l of ["label={t('code.treeBar.upload')}", "label={t('code.treeBar.newFolder')}", "label={t('common.refresh')}",
      "aria-label={t('code.treeBar.showHidden')}"])
      expect(bar).toContain(l)
    expect(bar).toContain('aria-pressed={hidden}')
    expect(bar).toContain('{hidden ? <Eye size={16} /> : <EyeOff size={16} />}')
    expect(tree).toContain("aria-label={t('code.tree.up')}")
  })
})

describe("the tree's right-click menu", () => {
  const acts = () => Object.fromEntries(['open', 'browse', 'root', 'copyPath', 'download', 'rename', 'zip', 'copy',
    'move', 'delete', 'newFolder', 'newFile', 'upload', 'paste'].map((k) => [k, vi.fn()])) as unknown as TreeActions
  const labels = (m: ReturnType<typeof treeMenu>) => m.filter((s) => s.length).map((s) => s.map((i) => i.label))
  const shared = [['Copy path'], ['Download', 'Rename…', 'Make a zip', 'Copy, then paste on any cluster',
    'Move, then paste in another folder'], ['Delete…']]

  it('on a file: Open, then the Files page menu without Edit in Code', () => {
    expect(labels(treeMenu('/home/jdoe/train.py', f('train.py'), false, acts()))).toEqual([['Open'], ...shared])
  })
  it('on a page: Open in browser too', () => {
    expect(labels(treeMenu('/home/jdoe/site/index.html', f('index.html'), false, acts()))[0])
      .toEqual(['Open', 'Open in browser'])
  })
  it('on an archive: Extract here', () => {
    expect(labels(treeMenu('/home/jdoe/results.tar.gz', f('results.tar.gz'), false, acts())).flat())
      .toContain('Extract here')
  })
  it("on a folder: make it the tree's, add to it, and Paste once something is put aside", () => {
    const m = labels(treeMenu('/home/jdoe/data', d('data'), true, acts()))
    expect(m).toEqual([["Open as the tree's folder"], ['New file…', 'New folder…', 'Upload files here…', 'Paste here'], ...shared])
    expect(labels(treeMenu('/home/jdoe/data', d('data'), false, acts()))[1]).toEqual(['New file…', 'New folder…', 'Upload files here…'])
  })
  it("on empty space: the tree's folder", () => {
    expect(labels(treeMenu('/home/jdoe', null, false, acts()))).toEqual([['New file…', 'New folder…', 'Upload files here…'],
      ['Copy path']])
  })
  it('each item does its own thing', () => {
    const a = acts()
    const m = treeMenu('/home/jdoe/data', d('data'), true, a).flat()
    const click = (l: string) => m.find((i) => i.label === l)!.onClick()
    click("Open as the tree's folder"); click('Delete…'); click('Paste here'); click('Download')
    expect(a.root).toHaveBeenCalledOnce()
    expect(a.delete).toHaveBeenCalledOnce()
    expect(a.paste).toHaveBeenCalledOnce()
    expect(a.download).toHaveBeenCalledOnce()
    expect(m.find((i) => i.label === 'Delete…')?.danger).toBe(true)
  })
})

// 2026-12-01: "I can't select multiple files or folders ... copy them or create a zip from them"
describe('picking several', () => {
  const rows = ['/home/jdoe/d/a', '/home/jdoe/d/b', '/home/jdoe/d/c', '/home/jdoe/d/e']
  it('Ctrl/⌘+click adds and drops, in one folder', () => {
    let p = pick(null, rows[0], '/home/jdoe/d', rows, 'toggle')
    p = pick(p, rows[2], '/home/jdoe/d', rows, 'toggle')
    expect(p?.paths).toEqual([rows[0], rows[2]])
    p = pick(p, rows[0], '/home/jdoe/d', rows, 'toggle')
    expect(p?.paths).toEqual([rows[2]])
    expect(pick(p, rows[2], '/home/jdoe/d', rows, 'toggle')).toBeNull()  // the last one dropped: nothing picked
  })
  it('Shift+click takes the rows between, either way', () => {
    const p = pick(null, rows[3], '/home/jdoe/d', rows, 'toggle')
    expect(pick(p, rows[1], '/home/jdoe/d', rows, 'range')?.paths).toEqual([rows[1], rows[2], rows[3]])
  })
  // 2026-12-06 report: click a file, then Shift+click one further down: only that one was picked (the first
  // click picks nothing, it opens the file), while going up from an earlier pick took the rows between
  it('Shift+click with nothing picked starts from the row you clicked last, down or up', () => {
    const d = '/home/jdoe/d'
    expect(pick(null, rows[3], d, rows, 'range', rows[0])).toEqual({ dir: d, paths: rows, anchor: rows[0] })
    expect(pick(null, rows[0], d, rows, 'range', rows[2])?.paths).toEqual([rows[0], rows[1], rows[2]])
    expect(pick(null, rows[1], d, rows, 'range', rows[1])?.paths).toEqual([rows[1]])
    // and Shift+click again moves the other end, keeping where it started
    const p = pick(null, rows[3], d, rows, 'range', rows[1])
    expect(pick(p, rows[0], d, rows, 'range', rows[1])?.paths).toEqual([rows[0], rows[1]])
  })
  it('a last click in another folder, or none, picks only the row', () => {
    const d = '/home/jdoe/d'
    expect(pick(null, rows[2], d, rows, 'range', '/home/jdoe/x/f')?.paths).toEqual([rows[2]])
    expect(pick(null, rows[2], d, rows, 'range')?.paths).toEqual([rows[2]])
    expect(pick(null, rows[2], d, rows, 'toggle', '/home/jdoe/x/f')?.paths).toEqual([rows[2]])
    expect(pick(null, rows[2], d, rows, 'toggle')?.paths).toEqual([rows[2]])
  })
  // 2026-12-11 owner: "I should be able to delete multiple files not just one". The file you had clicked looked
  // picked, yet Ctrl+click on the next one picked that one only
  it('Ctrl+click keeps the row you clicked before it, as a file manager does', () => {
    const d = '/home/jdoe/d'
    const p = pick(null, rows[2], d, rows, 'toggle', rows[0])
    expect(p).toEqual({ dir: d, paths: [rows[0], rows[2]], anchor: rows[2] })
    expect(pick(p, rows[0], d, rows, 'toggle', rows[0])?.paths).toEqual([rows[2]])  // again: it is let go
    expect(pick(null, rows[0], d, rows, 'toggle', rows[0])?.paths).toEqual([rows[0]])  // itself, once
  })
  it('the tree remembers the row a plain click opened', () => {
    expect(tree).toContain("pick(picked, path, dir, siblings, ev.shiftKey ? 'range' : 'toggle', clicked.current)")
    expect(tree).toContain('clicked.current = path')
    // PR 9 review: a row of the cluster shown before is no place to start from
    expect(tree).toContain("useEffect(() => { setPicked(null); clicked.current = '' }, [cluster, root])")
  })
  it('a click in another folder starts again there', () => {
    const p = pick(null, rows[0], '/home/jdoe/d', rows, 'toggle')
    expect(pick(p, '/home/jdoe/x/f', '/home/jdoe/x', ['/home/jdoe/x/f'], 'range'))
      .toEqual({ dir: '/home/jdoe/x', paths: ['/home/jdoe/x/f'], anchor: '/home/jdoe/x/f' })
  })
  it('the menu on several offers download, a zip, copy, move and delete', () => {
    const labels = manyMenu(3, { download: () => {}, zip: () => {}, copy: () => {}, move: () => {}, delete: () => {} })
      .flat().map((i) => i.label)
    expect(labels).toEqual(['Download 3 items', 'Make a zip of 3 items…', 'Copy, then paste on any cluster',
      'Move, then paste in another folder', 'Delete 3 items…'])
  })
})
