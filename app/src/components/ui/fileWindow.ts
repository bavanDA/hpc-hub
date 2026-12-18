// Popping a file preview (FileView, PdfDialog, MdDialog) out into its own native OS window so it can be dragged
// freely outside the HPC Hub window and onto other monitors. Uses the "tab-file-*" label prefix so it inherits
// the existing "tab-*" Tauri capabilities, and a high window number so its RPC call IDs never collide with other windows.
import { inTauri } from '../app/platform'
import { noted } from '../report/recent'
import { fileWindowAddress, type FileWindowSpec, type WindowBounds } from './fileWindowSpec'

export type { FileWindowKind, FileWindowSpec, WindowBounds } from './fileWindowSpec'
export { DRAG_OUT_PAD, fileWindowAddress, fileWindowSpecOf, outsideViewport, popOutBounds } from './fileWindowSpec'

let made = 0
let loading: Promise<typeof import('@tauri-apps/api/webviewWindow')> | undefined
const api = () => loading ??= import('@tauri-apps/api/webviewWindow').catch((e) => { loading = undefined; throw e })

export const canPopOutFile = () => inTauri

/** Open a file preview in its own native Tauri window. Returns true if the window was created. */
export async function openFileWindow(spec: Omit<FileWindowSpec, 'window'>, bounds?: WindowBounds): Promise<boolean> {
  if (!inTauri) return false
  const n = 10_000 + ((Date.now() % 80_000) + (++made))
  const label = `tab-file-${n}`
  const width = Math.max(360, Math.round(bounds?.width ?? 1000))
  const height = Math.max(260, Math.round(bounds?.height ?? 760))
  const place = bounds?.x !== undefined && bounds?.y !== undefined
    ? { x: Math.round(bounds.x), y: Math.round(bounds.y) }
    : { center: true }
  try {
    const { WebviewWindow } = await api()
    const win = new WebviewWindow(label, {
      url: fileWindowAddress(spec, n),
      title: spec.title,
      width,
      height,
      minWidth: 360,
      minHeight: 260,
      ...place,
    })
    void win.once('tauri://error', (e) => {
      noted('Could not open a window for the file preview')(new Error(String(e.payload)))
    })
    return true
  } catch (e) {
    noted('Could not open a window for the file preview')(e)
    return false
  }
}
