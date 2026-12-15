// 2026-11-30 report: "I can't drag and drop here". Files dragged onto Code's file tree upload into a folder there.
import { describe, expect, it } from 'vitest'

import { t } from '../../../i18n'
import tree from './Tree.tsx?raw'
import { dropDir, logical, uploading } from './treeDrop'

/** A stand-in for a row inside the tree: closest() walks up to the nearest data-drop. */
type Fake = { parent: Fake | null; drop: string | null }
const el = (drop: string | null, parent: Element | null = null): Element => {
  const me: Fake = { parent: parent as unknown as Fake | null, drop }
  const closest = () => {
    let at: Fake | null = me
    while (at && at.drop === null) at = at.parent
    return at ? { getAttribute: () => at.drop } : null
  }
  return Object.assign(me, { closest }) as unknown as Element
}
const treeOf = (...inside: Element[]) => ({ contains: (x: Element) => inside.includes(x) }) as unknown as Element

describe('where dropped files go', () => {
  const root = el('/home/jdoe/survey')
  const folder = el('/home/jdoe/survey/data', root)
  const file = el('/home/jdoe/survey', root)  // a file's row names its own folder
  const name = el(null, folder)  // the name text inside the folder's row
  const box = treeOf(root, folder, file, name)
  it('the folder under the pointer, a file\'s own folder, or the open folder in empty space', () => {
    expect(dropDir(folder, box)).toBe('/home/jdoe/survey/data')
    expect(dropDir(name, box)).toBe('/home/jdoe/survey/data')
    expect(dropDir(file, box)).toBe('/home/jdoe/survey')
    expect(dropDir(root, box)).toBe('/home/jdoe/survey')
  })
  it('nowhere outside the tree, so a drop on the editor uploads nothing', () => {
    expect(dropDir(el('/elsewhere'), box)).toBe(null)
    expect(dropDir(null, box)).toBe(null)
    expect(dropDir(folder, null)).toBe(null)
  })
  it('reads the pointer in page pixels on a scaled screen', () => {
    expect(logical({ x: 300, y: 150 }, 2)).toEqual({ x: 150, y: 75 })
    expect(logical({ x: 300, y: 150 }, 0)).toEqual({ x: 300, y: 150 })
  })
  it('says what is uploading where', () => {
    expect(uploading(['/home/me/Desktop/sample.pdf'], '/home/jdoe/survey/sample')).toBe('Uploading sample.pdf to sample')
    expect(uploading(['C:\\Users\\me\\a.txt', 'C:\\Users\\me\\b.txt'], '/home/jdoe/survey')).toBe('Uploading 2 items to survey')
  })
})

describe('the tree takes the drop', () => {
  it('listens for files from this computer, marks each row with its folder, and uploads there', () => {
    expect(tree).toContain('getCurrentWebview().onDragDropEvent(')
    expect(tree).toContain('data-drop={folder ? path : dir}')
    expect(tree).toContain('data-drop={root}')
    expect(tree).toContain("call<{ id: string }>('files.upload', { cluster, local_paths: paths, remote_dir: dir })")
  })
  it('shows the folder they would go to, and reloads it when the upload lands', () => {
    expect(tree).toContain("target === path ? 'bg-selected ring-2 ring-accent' : ''")
    expect(tree).toContain("t('code.tree.dropInto', { dir: target.split('/').pop() || target })")
    expect(t('code.tree.dropInto', { dir: 'data' })).toBe('Drop to upload into data')
    expect(tree).toContain("sent.current.set(id, { dir, copy: false })")
    expect(tree).toContain("toast(t(s.copy ? 'code.tree.copiedTo' : 'code.tree.uploadedTo', { dir: basename(s.dir) })); load(s.dir)")
  })
})
