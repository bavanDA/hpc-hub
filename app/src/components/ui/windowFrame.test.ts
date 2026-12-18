import { describe, expect, it } from 'vitest'

import {
  fileWindowAddress, fileWindowSpecOf, outsideViewport, popOutBounds,
} from './fileWindowSpec'
import {
  canDragFrom, clampRect, clearRect, defaultRect, EDGE_PAD, edgeCursor, FILE_VIEW_FRAME, loadRect, MD_DIALOG_FRAME,
  moveRect, PDF_DIALOG_FRAME, resizeRect, saveRect, type Rect,
} from './windowFrame'
import mainTsx from '../../main.tsx?raw'
import chatView from '../chat/ChatView.tsx?raw'
import fileView from '../chat/FileView.tsx?raw'
import mdDialog from '../files/MdDialog.tsx?raw'
import pdfDialog from '../pdf/PdfDialog.tsx?raw'

const VP = { width: 1600, height: 1000 }

function memoryStore(initial: Record<string, string> = {}) {
  const map = new Map(Object.entries(initial))
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => { map.set(k, v) },
    removeItem: (k: string) => { map.delete(k) },
  }
}

describe('windowFrame geometry', () => {
  it('centers the default frame at the spec width and height ratio', () => {
    expect(defaultRect(FILE_VIEW_FRAME, VP)).toEqual({ x: 300, y: 40, width: 1000, height: 920 })
  })

  it('fits the default frame inside a small viewport with its margin', () => {
    const r = defaultRect(FILE_VIEW_FRAME, { width: 700, height: 500 })
    expect(r.width).toBe(700 - FILE_VIEW_FRAME.margin * 2)
    expect(r.x).toBe(FILE_VIEW_FRAME.margin)
    expect(r.height).toBe(460)
    expect(r.y).toBe(20)
  })

  it('moves freely and stops at the viewport edges without resizing', () => {
    const start: Rect = { x: 300, y: 100, width: 800, height: 600 }
    expect(moveRect(FILE_VIEW_FRAME, start, 120, -40, VP)).toEqual({ x: 420, y: 60, width: 800, height: 600 })
    expect(moveRect(FILE_VIEW_FRAME, start, -1000, -1000, VP)).toEqual({ x: EDGE_PAD, y: EDGE_PAD, width: 800, height: 600 })
    expect(moveRect(FILE_VIEW_FRAME, start, 2000, 2000, VP)).toEqual({
      x: VP.width - EDGE_PAD - 800,
      y: VP.height - EDGE_PAD - 600,
      width: 800,
      height: 600,
    })
  })

  it('resizes east and south while anchoring top-left and clamping to min and viewport', () => {
    const start: Rect = { x: 200, y: 100, width: 600, height: 500 }
    expect(resizeRect(FILE_VIEW_FRAME, start, 'se', 150, 120, VP)).toEqual({ x: 200, y: 100, width: 750, height: 620 })
    expect(resizeRect(FILE_VIEW_FRAME, start, 'se', -900, -900, VP)).toEqual({
      x: 200, y: 100, width: FILE_VIEW_FRAME.minWidth, height: FILE_VIEW_FRAME.minHeight,
    })
    expect(resizeRect(FILE_VIEW_FRAME, start, 'se', 3000, 3000, VP)).toEqual({
      x: 200, y: 100, width: VP.width - EDGE_PAD - 200, height: VP.height - EDGE_PAD - 100,
    })
  })

  it('resizes west and north while strictly anchoring right and bottom edges', () => {
    const start: Rect = { x: 200, y: 150, width: 600, height: 500 }
    const right = start.x + start.width
    const bottom = start.y + start.height

    const bigger = resizeRect(FILE_VIEW_FRAME, start, 'nw', -100, -80, VP)
    expect(bigger).toEqual({ x: 100, y: 70, width: 700, height: 580 })
    expect(bigger.x + bigger.width).toBe(right)
    expect(bigger.y + bigger.height).toBe(bottom)

    // Dragging past minimum size must NOT shift the anchored right/bottom edges
    const min = resizeRect(FILE_VIEW_FRAME, start, 'nw', 900, 900, VP)
    expect(min.width).toBe(FILE_VIEW_FRAME.minWidth)
    expect(min.height).toBe(FILE_VIEW_FRAME.minHeight)
    expect(min.x + min.width).toBe(right)
    expect(min.y + min.height).toBe(bottom)

    // Dragging past viewport top/left must NOT shift the anchored right/bottom edges
    const capped = resizeRect(FILE_VIEW_FRAME, start, 'nw', -1000, -1000, VP)
    expect(capped.x).toBe(EDGE_PAD)
    expect(capped.y).toBe(EDGE_PAD)
    expect(capped.x + capped.width).toBe(right)
    expect(capped.y + capped.height).toBe(bottom)
  })

  it('resizes ne and sw corners with their respective opposite corners anchored', () => {
    const start: Rect = { x: 300, y: 200, width: 500, height: 400 }
    const ne = resizeRect(FILE_VIEW_FRAME, start, 'ne', 100, -50, VP)
    expect(ne).toEqual({ x: 300, y: 150, width: 600, height: 450 })
    expect(ne.y + ne.height).toBe(start.y + start.height)

    const sw = resizeRect(FILE_VIEW_FRAME, start, 'sw', -80, 90, VP)
    expect(sw).toEqual({ x: 220, y: 200, width: 580, height: 490 })
    expect(sw.x + sw.width).toBe(start.x + start.width)
  })

  it('clamps an existing rect when the viewport shrinks', () => {
    const saved: Rect = { x: 1100, y: 700, width: 900, height: 700 }
    const clamped = clampRect(FILE_VIEW_FRAME, saved, { width: 800, height: 600 })
    expect(clamped).toEqual({ x: EDGE_PAD, y: EDGE_PAD, width: 800 - EDGE_PAD * 2, height: 600 - EDGE_PAD * 2 })
  })

  it('maps each resize edge to the right CSS cursor', () => {
    expect(edgeCursor('n')).toBe('ns-resize')
    expect(edgeCursor('s')).toBe('ns-resize')
    expect(edgeCursor('e')).toBe('ew-resize')
    expect(edgeCursor('w')).toBe('ew-resize')
    expect(edgeCursor('nw')).toBe('nwse-resize')
    expect(edgeCursor('se')).toBe('nwse-resize')
    expect(edgeCursor('ne')).toBe('nesw-resize')
    expect(edgeCursor('sw')).toBe('nesw-resize')
  })

  it('ignores interactive controls inside the title bar when deciding whether to drag', () => {
    expect(canDragFrom(null)).toBe(true)
    expect(canDragFrom({ closest: () => null })).toBe(true)
    expect(canDragFrom({ closest: (s) => s.includes('button') ? {} : null })).toBe(false)
  })
})

describe('windowFrame persistence', () => {
  it('remembers and restores a custom frame, clamped to the current viewport', () => {
    const store = memoryStore()
    expect(loadRect(FILE_VIEW_FRAME, VP, store).custom).toBe(false)

    const custom: Rect = { x: 80, y: 60, width: 720, height: 540 }
    saveRect(FILE_VIEW_FRAME, custom, store)
    expect(loadRect(FILE_VIEW_FRAME, VP, store)).toEqual({ rect: custom, custom: true })

    // Clamped when opened later in a smaller window
    expect(loadRect(FILE_VIEW_FRAME, { width: 600, height: 400 }, store)).toEqual({
      rect: { x: EDGE_PAD, y: EDGE_PAD, width: 600 - EDGE_PAD * 2, height: 400 - EDGE_PAD * 2 },
      custom: true,
    })

    clearRect(FILE_VIEW_FRAME, store)
    expect(loadRect(FILE_VIEW_FRAME, VP, store)).toEqual({ rect: defaultRect(FILE_VIEW_FRAME, VP), custom: false })
  })

  it('falls back to the default frame if storage holds invalid data', () => {
    const badJson = memoryStore({ [FILE_VIEW_FRAME.key]: '{not json' })
    expect(loadRect(FILE_VIEW_FRAME, VP, badJson)).toEqual({ rect: defaultRect(FILE_VIEW_FRAME, VP), custom: false })

    const badShape = memoryStore({ [FILE_VIEW_FRAME.key]: JSON.stringify({ x: 10, y: 10, width: -5, height: 200 }) })
    expect(loadRect(FILE_VIEW_FRAME, VP, badShape)).toEqual({ rect: defaultRect(FILE_VIEW_FRAME, VP), custom: false })
  })

  it('uses distinct storage keys for each preview window type', () => {
    const keys = new Set([FILE_VIEW_FRAME.key, PDF_DIALOG_FRAME.key, MD_DIALOG_FRAME.key])
    expect(keys.size).toBe(3)
  })
})

describe('preview windows wire up move, resize, and pop-out outside the main window', () => {
  it('FileView uses useWindowFrame on desktop with pop-out, and stays fixed on phone', () => {
    expect(fileView).toContain('const frame = useWindowFrame(FILE_VIEW_FRAME, !phone, poppable ? popOut : undefined)')
    expect(fileView).toContain('{...frame.dragProps}')
    expect(fileView).toContain('{frame.handles}')
    expect(fileView).toContain("frame.dragging ? 'pointer-events-none select-none' : ''")
    expect(fileView).toContain("t('app.openInWindow')")
    expect(chatView).toContain('phone={phone}')
  })

  it('PdfDialog and MdDialog use useWindowFrame with pop-out, with PdfDialog disabling it in focus mode', () => {
    expect(pdfDialog).toContain('const frame = useWindowFrame(PDF_DIALOG_FRAME, !focused, poppable ? popOut : undefined)')
    expect(pdfDialog).toContain('{...frame.dragProps}')
    expect(pdfDialog).toContain('{frame.handles}')
    expect(mdDialog).toContain('const frame = useWindowFrame(MD_DIALOG_FRAME, true, poppable ? popOut : undefined)')
    expect(mdDialog).toContain('{...frame.dragProps}')
    expect(mdDialog).toContain('{frame.handles}')
  })

  it('encodes and parses standalone file preview window specs and drag-out bounds', () => {
    const url = fileWindowAddress({ kind: 'file', cluster: 'yale', path: '/a/dscan7.pdf', title: 'dscan7.pdf' }, 10042)
    expect(url).toContain('fileView=1')
    const spec = fileWindowSpecOf(url.slice(url.indexOf('?')))
    expect(spec).toEqual({
      window: 10042, kind: 'file', cluster: 'yale', path: '/a/dscan7.pdf', title: 'dscan7.pdf', subtitle: undefined,
    })
    expect(fileWindowSpecOf('?window=2&cluster=yale&session=s')).toBeNull()

    expect(outsideViewport(100, 100, { width: 1200, height: 800 })).toBe(false)
    expect(outsideViewport(-30, 100, { width: 1200, height: 800 })).toBe(true)
    expect(outsideViewport(1230, 100, { width: 1200, height: 800 })).toBe(true)
    expect(popOutBounds(-400, 120, 80, 20, { width: 900, height: 700 })).toEqual({
      x: -480, y: 100, width: 900, height: 700,
    })
    expect(mainTsx).toContain('fileWindow ? <PageBoundary whole><FileWindowPage /></PageBoundary>')
  })
})
