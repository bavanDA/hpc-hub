// 2026-12-01, owner: the Code page's file tree should work like Colab's Files pane. Go up a folder with "..", see
// where you are, follow the file you open (a PDF opened and the tree "didn't change"), and right-click any file or
// folder to copy, download and more.
import { t, tn } from '../../../i18n'
import type { Entry } from '../../../types/files'
import type { MenuItem } from '../../files/ContextMenu'
import { isDir, isText, kind, parent } from '../../files/format'
import { menuFor } from '../../files/menu'
import { isPage } from './here'
import { inside } from './paths'

/** Text and code open in the editor, PDFs and pictures in their viewers; anything else goes to Files. */
export const opens = (e: Entry) => isText(e) || kind(e) === 'pdf' || kind(e) === 'image'
  || /\.(out|err|log|slurm|sbatch|cfg|ini|c|h|cc|cpp|hpp|cu|f|f90|f95|jl|r|m|R)$/i.test(e.name) || !e.name.includes('.')

/** The folder ".." goes to; null at "/" (nothing is above it). */
export const upOne = (root: string): string | null => (!root || root === '/' ? null : parent(root))

export type Crumb = { label: string; path: string }

/** Where the tree is, as parts a click goes back to: "~" and the folders under home, or "/" and each folder. */
export function crumbs(root: string, home: string): Crumb[] {
  const h = home.replace(/\/+$/, '')
  const r = root.replace(/\/+$/, '') || '/'
  const [first, start] = h && h !== '/' && inside(r, h) ? [{ label: '~', path: h }, h] : [{ label: '/', path: '/' }, '']
  let at = start
  return [first, ...r.slice(start.length).split('/').filter(Boolean).map((name) => {
    at = `${at}/${name}`
    return { label: name, path: at }
  })]
}

/** The folders to unfold so path shows in a tree open at root, outermost first; null when it is not under root. */
export function unfold(path: string, root: string): string[] | null {
  if (!root || !inside(path, root) || path.replace(/\/+$/, '') === root.replace(/\/+$/, '')) return null
  let at = root.replace(/\/+$/, '')
  const names = path.slice(at.length).split('/').filter(Boolean).slice(0, -1)
  return names.map((name) => (at = `${at}/${name}`))
}

/** The tree's folder once path opens: root when path is in it, else the closest folder you know that holds it (home,
 *  a project, one opened before), else path's own folder. */
export function followRoot(path: string, root: string, known: string[]): string {
  if (root && inside(path, root)) return root
  const best = known.filter((k) => k && k !== path && inside(path, k)).sort((a, b) => b.length - a.length)[0]
  return best ?? parent(path)
}

export type TreeActions = {
  open: () => void; browse: () => void; root: () => void; copyPath: () => void; download: () => void
  rename: () => void; zip: () => void; copy: () => void; move: () => void; delete: () => void
  newFolder: () => void; newFile: () => void; upload: () => void; paste: () => void
}

/** The tree's right-click menu: on a file, on a folder, or on empty space (entry null: the tree's folder). The Files
 *  page's menu, less what belongs to that page (Edit in Code, VS Code), with the tree's own Open first. */
export function treeMenu(path: string, entry: Entry | null, canPaste: boolean, a: TreeActions): MenuItem[][] {
  const files = menuFor(entry, canPaste, { ...a, edit: () => {} })
  const newFile = { label: t('code.treeMenu.newFileMenu'), onClick: a.newFile }
  if (!entry) return [[newFile, ...files[0]], ...files.slice(1)]
  const here = [newFile, { label: t('code.files.menu.newFolder'), onClick: a.newFolder },
    { label: t('code.files.menu.uploadHere'), onClick: a.upload },
    ...(canPaste ? [{ label: t('code.files.menu.pasteHere'), onClick: a.paste }] : [])]
  const first = isDir(entry) ? [{ label: t('code.treeMenu.openAsRoot'), onClick: a.root }]
    : [{ label: t('common.open'), onClick: a.open },
      ...(isPage(path) ? [{ label: t('code.treeMenu.openInBrowser'), onClick: a.browse }] : [])]
  return [first, isDir(entry) ? here : [], ...files.slice(1)]
}

/** Several files and folders picked in one folder (2026-12-01: "I can't select multiple files or folders ... copy
 *  them or create a zip from them"). One folder at a time, so copy, move and zip have one place they come from. */
export type Picked = { dir: string; paths: string[]; anchor: string }

/** Ctrl/⌘+click (toggle) adds or drops one; Shift+click (range) takes everything from the last one clicked to this
 *  one, in the order shown. A click in another folder starts again there. siblings: that folder's rows, in order.
 *  last: the row you clicked last without a key held (it opened the file, and picked nothing): a Shift+click with
 *  nothing picked yet starts from it, and a Ctrl/⌘+click keeps it, as in a file manager. It started from nothing, so it took only the row
 *  clicked (2026-12-06 report: "it will only choose those two files", the open one and that one). */
export function pick(was: Picked | null, path: string, dir: string, siblings: string[], how: 'toggle' | 'range',
  last = ''): Picked | null {
  if (!was || was.dir !== dir) {
    const a = siblings.indexOf(last), b = siblings.indexOf(path)
    if (a < 0 || b < 0 || a === b) return { dir, paths: [path], anchor: path }
    if (how === 'toggle') return { dir, paths: [last, path], anchor: path }
    return { dir, paths: siblings.slice(Math.min(a, b), Math.max(a, b) + 1), anchor: last }
  }
  if (how === 'range') {
    const a = siblings.indexOf(was.anchor), b = siblings.indexOf(path)
    if (a < 0 || b < 0) return { dir, paths: [path], anchor: path }
    return { dir, paths: siblings.slice(Math.min(a, b), Math.max(a, b) + 1), anchor: was.anchor }
  }
  const paths = was.paths.includes(path) ? was.paths.filter((p) => p !== path) : [...was.paths, path]
  return paths.length ? { dir, paths, anchor: path } : null
}

export type ManyActions = { download: () => void; zip: () => void; copy: () => void; move: () => void
  delete: () => void }

/** The menu on several picked items: the Files page's, with Make a zip of them all. */
export function manyMenu(count: number, a: ManyActions): MenuItem[][] {
  return [
    [{ label: tn('code.files.menu.downloadMany', count), onClick: a.download },
      { label: tn('code.treeMenu.zipMany', count), onClick: a.zip },
      { label: t('code.files.menu.copyThenPaste'), onClick: a.copy },
      { label: t('code.files.menu.moveThenPaste'), onClick: a.move }],
    [{ label: tn('code.files.menu.deleteMany', count), onClick: a.delete, danger: true }],
  ]
}
