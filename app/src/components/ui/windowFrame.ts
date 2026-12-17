// Geometry and remembered bounds for movable, resizable overlay windows (such as FileView, PdfDialog, MdDialog).
export type Rect = { x: number; y: number; width: number; height: number }
export type Viewport = { width: number; height: number }
export type Edge = 'n' | 's' | 'e' | 'w' | 'ne' | 'nw' | 'se' | 'sw'

export type FrameSpec = {
  key: string
  width: number
  heightRatio: number
  minWidth: number
  minHeight: number
  margin: number
}

/** Minimum inset from the viewport edges so the title bar and all resize handles remain reachable. */
export const EDGE_PAD = 8

export const FILE_VIEW_FRAME: FrameSpec = {
  key: 'fileView.frame', width: 1000, heightRatio: 0.92, minWidth: 360, minHeight: 260, margin: 16,
}
export const PDF_DIALOG_FRAME: FrameSpec = {
  key: 'pdfDialog.frame', width: 1200, heightRatio: 0.96, minWidth: 420, minHeight: 300, margin: 12,
}
export const MD_DIALOG_FRAME: FrameSpec = {
  key: 'mdDialog.frame', width: 1200, heightRatio: 0.96, minWidth: 420, minHeight: 300, margin: 12,
}

const clamp = (value: number, low: number, high: number) => Math.max(low, Math.min(high, value))

function edgePad(vp: Viewport): number {
  return Math.max(0, Math.min(EDGE_PAD, Math.floor(Math.min(vp.width, vp.height) / 4)))
}

/** Centered default rectangle for a viewport. */
export function defaultRect(spec: FrameSpec, vp: Viewport): Rect {
  const margin = Math.max(0, Math.min(spec.margin, Math.floor(Math.min(vp.width, vp.height) / 4)))
  const maxW = Math.max(1, vp.width - margin * 2)
  const maxH = Math.max(1, vp.height - margin * 2)
  const width = Math.round(Math.min(spec.width, maxW))
  const height = Math.round(Math.min(Math.round(vp.height * spec.heightRatio), maxH))
  return {
    x: Math.round((vp.width - width) / 2),
    y: Math.round((vp.height - height) / 2),
    width,
    height,
  }
}

/** Keep a window within the viewport bounds and above its minimum size. */
export function clampRect(spec: FrameSpec, rect: Rect, vp: Viewport): Rect {
  const pad = edgePad(vp)
  const maxW = Math.max(1, vp.width - pad * 2)
  const maxH = Math.max(1, vp.height - pad * 2)
  const minW = Math.min(spec.minWidth, maxW)
  const minH = Math.min(spec.minHeight, maxH)
  const width = Math.round(clamp(rect.width, minW, maxW))
  const height = Math.round(clamp(rect.height, minH, maxH))
  const x = Math.round(clamp(rect.x, pad, Math.max(pad, vp.width - pad - width)))
  const y = Math.round(clamp(rect.y, pad, Math.max(pad, vp.height - pad - height)))
  return { x, y, width, height }
}

/** Translate a window by (dx, dy) while staying inside the viewport. */
export function moveRect(spec: FrameSpec, start: Rect, dx: number, dy: number, vp: Viewport): Rect {
  return clampRect(spec, { ...start, x: start.x + dx, y: start.y + dy }, vp)
}

/** Resize a window from one edge or corner while anchoring the opposite edge(s). */
export function resizeRect(spec: FrameSpec, start: Rect, edge: Edge, dx: number, dy: number, vp: Viewport): Rect {
  const pad = edgePad(vp)
  const maxW = Math.max(1, vp.width - pad * 2)
  const maxH = Math.max(1, vp.height - pad * 2)
  const minW = Math.min(spec.minWidth, maxW)
  const minH = Math.min(spec.minHeight, maxH)

  let { x, y, width, height } = start

  if (edge.includes('e')) {
    const avail = Math.max(minW, vp.width - pad - start.x)
    width = Math.round(clamp(start.width + dx, minW, avail))
  } else if (edge.includes('w')) {
    const right = start.x + start.width
    const maxX = right - minW
    x = Math.round(clamp(start.x + dx, Math.min(pad, maxX), maxX))
    width = Math.round(right - x)
  }

  if (edge.includes('s')) {
    const avail = Math.max(minH, vp.height - pad - start.y)
    height = Math.round(clamp(start.height + dy, minH, avail))
  } else if (edge.includes('n')) {
    const bottom = start.y + start.height
    const maxY = bottom - minH
    y = Math.round(clamp(start.y + dy, Math.min(pad, maxY), maxY))
    height = Math.round(bottom - y)
  }

  return clampRect(spec, { x, y, width, height }, vp)
}

export function edgeCursor(edge: Edge): string {
  if (edge === 'n' || edge === 's') return 'ns-resize'
  if (edge === 'e' || edge === 'w') return 'ew-resize'
  if (edge === 'nw' || edge === 'se') return 'nwse-resize'
  return 'nesw-resize'
}

const INTERACTIVE = 'button, a, input, select, textarea, [role="button"]'

/** True when a header click did not land on an interactive control inside the header. */
export function canDragFrom(target: { closest?: (selector: string) => unknown } | null): boolean {
  return !target?.closest?.(INTERACTIVE)
}

function isRect(v: unknown): v is Rect {
  if (!v || typeof v !== 'object') return false
  const r = v as Record<string, unknown>
  return typeof r.x === 'number' && Number.isFinite(r.x)
    && typeof r.y === 'number' && Number.isFinite(r.y)
    && typeof r.width === 'number' && Number.isFinite(r.width) && r.width > 0
    && typeof r.height === 'number' && Number.isFinite(r.height) && r.height > 0
}

export function loadRect(
  spec: FrameSpec,
  vp: Viewport,
  store: Pick<Storage, 'getItem'> | null = safeStorage(),
): { rect: Rect; custom: boolean } {
  try {
    const raw = store?.getItem(spec.key)
    if (raw) {
      const parsed: unknown = JSON.parse(raw)
      if (isRect(parsed)) return { rect: clampRect(spec, parsed, vp), custom: true }
    }
  } catch { /* quiet: invalid or unavailable stored window bounds */ }
  return { rect: defaultRect(spec, vp), custom: false }
}

export function saveRect(spec: FrameSpec, rect: Rect, store: Pick<Storage, 'setItem'> | null = safeStorage()) {
  try { store?.setItem(spec.key, JSON.stringify(rect)) } catch { /* quiet: no storage */ }
}

export function clearRect(spec: FrameSpec, store: Pick<Storage, 'removeItem'> | null = safeStorage()) {
  try { store?.removeItem(spec.key) } catch { /* quiet: no storage */ }
}

function safeStorage(): Storage | null {
  try { return typeof localStorage === 'undefined' ? null : localStorage } catch { return null }  // quiet: no storage
}
