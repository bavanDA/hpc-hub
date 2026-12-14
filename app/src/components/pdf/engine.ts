import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'

import { iterableStreams } from './streams'

type Lib = typeof import('pdfjs-dist')
type Viewer = typeof import('pdfjs-dist/web/pdf_viewer.mjs')

const FILES = {
  ...import.meta.glob('/node_modules/pdfjs-dist/standard_fonts/*.{pfb,ttf}', { query: '?url', import: 'default',
    eager: true }),
  ...import.meta.glob('/node_modules/pdfjs-dist/wasm/*.wasm', { query: '?url', import: 'default', eager: true }),
  ...import.meta.glob('/node_modules/pdfjs-dist/cmaps/*.bcmap', { query: '?url', import: 'default', eager: true }),
} as Record<string, string>
const byName = Object.fromEntries(Object.entries(FILES).map(([k, v]) => [k.split('/').pop()!, v]))
const fetched = new Map<string, Promise<ArrayBuffer>>()

/** Hands pdf.js the bundled fonts, cmaps and decoders (cached across documents). */
class BundledData {
  async fetch({ filename }: { kind: string; filename: string }): Promise<Uint8Array> {
    const url = byName[filename]
    if (!url) throw new Error(`No bundled ${filename}`)
    let pending = fetched.get(filename)
    if (!pending) {
      pending = fetch(url).then((r) => {
        if (!r.ok) throw new Error(`Failed to load ${filename}`)
        return r.arrayBuffer()
      })
      fetched.set(filename, pending)
    }
    // Slice a fresh copy so pdf.js transferring the buffer into the worker never detaches our cached ArrayBuffer
    return new Uint8Array((await pending).slice(0))
  }
}

let loading: Promise<{ lib: Lib; viewer: Viewer }> | null = null
let sharedWorker: InstanceType<Lib['PDFWorker']> | null = null

export function engine() {
  loading ??= (async () => {
    iterableStreams()  // before pdf.js: it reads page text with for await over a stream (Linux's WebKit can't)
    const lib = await import('pdfjs-dist')
    lib.GlobalWorkerOptions.workerSrc = workerUrl
    ;(globalThis as { pdfjsLib?: Lib }).pdfjsLib = lib  // the viewer module reads pdf.js from here
    const viewer = await import('pdfjs-dist/web/pdf_viewer.mjs')
    return { lib, viewer }
  })()
  return loading
}

function workerFor(lib: Lib) {
  if (!sharedWorker || sharedWorker.destroyed) sharedWorker = new lib.PDFWorker()
  return sharedWorker
}

export function open(lib: Lib, data: Uint8Array) {
  // enableHWA: GPU-accelerated 2D canvases instead of software willReadFrequently; reuse one worker across opens
  return lib.getDocument({ data: data.slice(), worker: workerFor(lib), BinaryDataFactory: BundledData,
    useWorkerFetch: false, useSystemFonts: false, isEvalSupported: false, enableHWA: true, enableXfa: false,
  } as Parameters<Lib['getDocument']>[0])
}
