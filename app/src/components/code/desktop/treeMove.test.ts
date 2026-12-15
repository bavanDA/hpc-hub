import { describe, expect, it } from 'vitest'

import { canMove, dragged, EDGE_SPEED, edgeScroll, farEnough, rowAt } from './treeMove'
import tree from './Tree.tsx?raw'
import drag from './useRowDrag.tsx?raw'
import menu from './useTreeMenu.tsx?raw'

const parent = (p: string) => p.slice(0, p.lastIndexOf('/')) || '/'
const R = '/home/jdoe/k-clique'

// 2026-12-08 owner: "when I hold a file, I should be able to move it"
describe('dragging rows of the Code tree onto a folder', () => {
  it('a small wobble is still a click', () => {
    expect(farEnough({ x: 10, y: 10 }, { x: 14, y: 13 })).toBe(false)
    expect(farEnough({ x: 10, y: 10 }, { x: 10, y: 17 })).toBe(true)
  })
  it('moves only where it means something', () => {
    expect(canMove([`${R}/report.pdf`], `${R}/papers`, parent)).toBe(true)
    expect(canMove([`${R}/report.pdf`], R, parent)).toBe(false)  // already there
    expect(canMove([`${R}/papers`], `${R}/papers`, parent)).toBe(false)  // onto itself
    expect(canMove([`${R}/papers`], `${R}/papers/old`, parent)).toBe(false)  // into itself
    expect(canMove([`${R}/papers`], `${R}/papers2`, parent)).toBe(true)  // a name that only starts the same
    expect(canMove([`${R}/a.txt`, `${R}/src/b.txt`], `${R}/src`, parent)).toBe(true)  // one of them still moves
    expect(canMove([`${R}/a.txt`], null, parent)).toBe(false)  // let go outside the tree
    expect(canMove([], `${R}/src`, parent)).toBe(false)
  })
  it('drags the picked rows when the press is on one of them', () => {
    expect(dragged(`${R}/a`, [`${R}/a`, `${R}/b`])).toEqual([`${R}/a`, `${R}/b`])
    expect(dragged(`${R}/c`, [`${R}/a`, `${R}/b`])).toEqual([`${R}/c`])
    expect(dragged(`${R}/c`, undefined)).toEqual([`${R}/c`])
  })
  it('the tree uses pointer events and the menu\'s move', () => {
    expect(tree).toContain('onPointerDown={(ev) => drag.press(ev, path)}')
    expect(tree).toContain('menu.moveInto(')
    expect(tree).not.toContain('draggable')
    expect(drag).toContain("t('code.tree.moveInto'")  // not "upload" while moving
    expect(menu).toMatch(/return \{[^}]*moveInto/)
  })
})

// 2026-12-08 owner: "it is working but super laggy and slow", and the moved PDF's tab said it was gone
describe('a drag that keeps up, and tabs that follow', () => {
  it('moves the label through its ref, once a frame, and lights a folder only when it changes', () => {
    expect(drag).toContain('requestAnimationFrame(show)')
    expect(drag).toContain('ghost.current.style.transform')
    expect(drag).toContain('if (lit !== last)')
    expect(drag).not.toContain('setMoving({ x:')  // no redraw of the tree on each move
  })
  // 2026-12-11 owner: "it is very lagging when I drag": each folder passed drew the whole tree again
  it('draws the tree at the start and the end of a drag, never for a folder it passes', () => {
    expect(drag.match(/setMoving\(/g)).toHaveLength(2)
    expect(drag).not.toMatch(/setTarget|elementFromPoint/)
    expect(drag).toContain("r.setAttribute('data-lit', '')")
    expect(tree).toContain('data-lit:bg-selected')
  })
  it('a sheet over the window keeps the rows, their tips and the PDF still', () => {
    expect(drag).toContain('className="fixed inset-0 z-40 cursor-grabbing"')
    expect(drag).toContain("window.addEventListener('wheel', wheel")  // and the wheel still scrolls the list
  })
  it('open tabs follow the move', () => {
    expect(menu).toContain('movedFiles(cluster, p,')
  })
})

// 2026-12-11 owner: "when I drag and put it up, the files should scroll"
describe('a drag at the edge of the list scrolls it', () => {
  const box = { left: 100, right: 400, top: 200, bottom: 800 }
  it('up near the top, down near the bottom, not in the middle', () => {
    expect(edgeScroll({ x: 200, y: 210 }, box)).toBeLessThan(0)
    expect(edgeScroll({ x: 200, y: 790 }, box)).toBeGreaterThan(0)
    expect(edgeScroll({ x: 200, y: 500 }, box)).toBe(0)
  })
  it('quicker the closer, and full speed past the edge', () => {
    expect(-edgeScroll({ x: 200, y: 205 }, box)).toBeGreaterThan(-edgeScroll({ x: 200, y: 235 }, box))
    expect(edgeScroll({ x: 200, y: 120 }, box)).toBe(-EDGE_SPEED)  // over the path line above the list
    expect(edgeScroll({ x: 200, y: 999 }, box)).toBe(EDGE_SPEED)
  })
  it('not beside the list, and a very short list keeps a still middle', () => {
    expect(edgeScroll({ x: 450, y: 205 }, box)).toBe(0)
    expect(edgeScroll({ x: 99, y: 205 }, box)).toBe(0)
    expect(edgeScroll({ x: 200, y: 230 }, { ...box, bottom: 260 })).toBe(0)
    expect(edgeScroll({ x: 200, y: 200 }, { ...box, bottom: 200 })).toBe(0)
  })
  it('keeps going while the pointer is held still at the edge, and files from this computer scroll it too', () => {
    expect(drag).toContain('frame = goes ? requestAnimationFrame(show) : 0')
    expect(tree).toContain('edgeScroll(logical(p.position, window.devicePixelRatio)')
  })
})

describe('the row under the pointer', () => {
  const row = (i: number) => ({ top: i * 28, bottom: i * 28 + 28 })
  it('is found by its place', () => {
    expect(rowAt(10, row, 0)).toBe(0)
    expect(rowAt(10, row, 28)).toBe(1)
    expect(rowAt(10, row, 279)).toBe(9)
  })
  it('none above, below, between two or in an empty list', () => {
    expect(rowAt(10, row, -1)).toBe(-1)
    expect(rowAt(10, row, 280)).toBe(-1)
    expect(rowAt(2, (i) => ({ top: i * 40, bottom: i * 40 + 28 }), 33)).toBe(-1)
    expect(rowAt(0, row, 5)).toBe(-1)
  })
  it('asks a few rows of a big folder, not all', () => {
    let asked = 0
    expect(rowAt(5000, (i) => { asked++; return row(i) }, 28 * 4321 + 3)).toBe(4321)
    expect(asked).toBeLessThan(14)
  })
})

// 2026-12-11 owner: "I should be able to delete multiple files not just one"
describe('deleting several', () => {
  it('the bar under the tree and the Delete key delete what is picked', () => {
    expect(tree).toContain('onClick={() => remove(picked.paths)}')
    expect(tree).toContain("if (ev.key === 'Delete' || (isMac && ev.metaKey && ev.key === 'Backspace')) remove(picked?.paths ?? [path])")
  })
  it('asks first, and names them', () => {
    expect(menu).toContain('items.slice(0, NAMED).map(')
    expect(menu.match(/'files\.delete'/g)).toHaveLength(2)
    expect(menu).toContain('delete: () => entry && remove([{ path, entry }])')
  })
})

// 2026-12-11 owner: "if I click f2, I should be able to rename"
describe('renaming with F2', () => {
  it('works on a file or a folder of the tree, never on ".."', () => {
    expect(tree).toContain("else if (ev.key === 'F2' && all[i].dataset.drop) menu.rename(path)")
    expect(tree.match(/<button type="button" data-row data-path=\{up\}[^>]*>/)?.[0]).not.toContain('data-drop')
  })
  it('is the same rename as the menu, and the open tab follows the new name', () => {
    expect(menu).toContain('rename: () => rename(path),')
    expect(menu.match(/'files\.rename'/g)).toHaveLength(1)
    expect(menu).toContain("movedFiles(cluster, path, `${parent(path).replace(/\\/+$/, '')}/${n}`)")
  })
})
