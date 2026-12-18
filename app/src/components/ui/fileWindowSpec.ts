// Pure URL spec and drag-out bounds math for popped-out file preview windows (no DOM/Tauri imports, testable in Node).
export type FileWindowKind = 'file' | 'pdf' | 'md'

export type FileWindowSpec = {
  window: number
  kind: FileWindowKind
  cluster: string
  path: string
  title: string
  subtitle?: string
}

export type WindowBounds = { x?: number; y?: number; width: number; height: number }

export const DRAG_OUT_PAD = 20

/** True once the pointer has moved beyond the main window's edges during a move drag. */
export function outsideViewport(x: number, y: number, vp: { width: number; height: number }, pad = DRAG_OUT_PAD): boolean {
  return x < -pad || y < -pad || x > vp.width + pad || y > vp.height + pad
}

/** Screen-space bounds for a newly popped-out window placed directly under the cursor at its grab point. */
export function popOutBounds(
  screenX: number,
  screenY: number,
  grabX: number,
  grabY: number,
  size: { width: number; height: number },
): Required<WindowBounds> {
  return {
    x: Math.round(screenX - grabX),
    y: Math.round(screenY - grabY),
    width: Math.max(360, Math.round(size.width)),
    height: Math.max(260, Math.round(size.height)),
  }
}

export function fileWindowAddress(spec: Omit<FileWindowSpec, 'window'>, n: number): string {
  const q = new URLSearchParams({
    window: String(n),
    fileView: '1',
    kind: spec.kind,
    cluster: spec.cluster,
    path: spec.path,
    title: spec.title,
  })
  if (spec.subtitle) q.set('subtitle', spec.subtitle)
  return `index.html?${q}`
}

export function fileWindowSpecOf(search: string): FileWindowSpec | null {
  const q = new URLSearchParams(search)
  if (q.get('fileView') !== '1') return null
  const n = Number(q.get('window')) || 0
  const cluster = q.get('cluster') ?? ''
  const path = q.get('path') ?? ''
  if (n < 1 || !cluster || !path) return null
  const rawKind = q.get('kind')
  const kind: FileWindowKind = rawKind === 'pdf' || rawKind === 'md' ? rawKind : 'file'
  const title = q.get('title') || path.split('/').pop() || path
  const subtitle = q.get('subtitle') || undefined
  return { window: n, kind, cluster, path, title, subtitle }
}
