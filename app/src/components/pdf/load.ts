import { call } from '../../rpc'

type Chunk = { data: string; total: number }
type FileUrl = { url: string; size: number; mtime: number }
type Cached = { data: Uint8Array; url: string; size: number }

const MAX_CACHE_ITEMS = 8
const MAX_CACHE_BYTES = 80 * 1024 * 1024
const CACHE = new Map<string, Cached>()
let cacheBytes = 0

function remember(key: string, entry: Cached) {
  const old = CACHE.get(key)
  if (old) { CACHE.delete(key); cacheBytes = Math.max(0, cacheBytes - old.data.byteLength) }
  if (entry.data.byteLength > MAX_CACHE_BYTES) return
  CACHE.set(key, entry)
  cacheBytes += entry.data.byteLength
  while (CACHE.size > MAX_CACHE_ITEMS || cacheBytes > MAX_CACHE_BYTES) {
    const first = CACHE.keys().next().value
    if (first === undefined) break
    const dropped = CACHE.get(first)
    CACHE.delete(first)
    if (dropped) cacheBytes = Math.max(0, cacheBytes - dropped.data.byteLength)
  }
}

export function fromBase64(text: string): Uint8Array {
  const raw = atob(text)
  const out = new Uint8Array(raw.length)
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i)
  return out
}

async function fetchBinary(url: string, size: number, onProgress?: (done: number) => void, signal?: AbortSignal):
  Promise<Uint8Array> {
  const res = await fetch(url, { signal })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  if (!res.body || !onProgress) {
    const out = new Uint8Array(await res.arrayBuffer())
    onProgress?.(1)
    return out
  }
  const reader = res.body.getReader()
  const parts: Uint8Array[] = []
  let got = 0
  const total = Math.max(1, size || Number(res.headers.get('content-length')) || 1)
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    if (value?.byteLength) {
      parts.push(value)
      got += value.byteLength
      onProgress(Math.min(1, got / total))
    }
  }
  if (parts.length === 1) return parts[0]
  const out = new Uint8Array(got)
  let at = 0
  for (const p of parts) { out.set(p, at); at += p.length }
  return out
}

async function readChunks(cluster: string, path: string, onProgress?: (done: number) => void, signal?: AbortSignal):
  Promise<Uint8Array> {
  const parts: Uint8Array[] = []
  let offset = 0, total = Infinity
  while (offset < total) {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
    const c = await call<Chunk>('latex.chunk', { cluster, path, offset })
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
    total = c.total
    const bytes = fromBase64(c.data)
    if (!bytes.length) break
    parts.push(bytes)
    offset += bytes.length
    onProgress?.(Math.min(1, offset / Math.max(1, total)))
  }
  if (parts.length === 1) return parts[0]
  const out = new Uint8Array(offset)
  let at = 0
  for (const p of parts) { out.set(p, at); at += p.length }
  return out
}

/** A file's bytes from a cluster: fast cached loopback HTTP stream when available, else base64 chunks. */
export async function readFile(cluster: string, path: string, onProgress?: (done: number) => void,
  signal?: AbortSignal): Promise<Uint8Array> {
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  const key = `${cluster}\0${path}`
  let info: FileUrl | null = null
  try {
    info = await call<FileUrl>('latex.file_url', { cluster, path })
  } catch (e) {
    // Any failure of the fast path (demo, an older backend, a loopback the phone can't use, a read that failed):
    // the chunks below read the file, or say why they can't
    console.warn('PDF: fast loading failed, reading in chunks', e)
  }
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  // no url: too big for the backend's cache, read in chunks
  if (info?.url) {
    // the url changes whenever the backend read the file again (also a rewrite within the same second)
    const hit = CACHE.get(key)
    if (hit && hit.url === info.url && hit.size === info.size) {
      CACHE.delete(key)
      CACHE.set(key, hit)
      onProgress?.(1)
      return hit.data
    }
    try {
      const data = await fetchBinary(info.url, info.size, onProgress, signal)
      remember(key, { data, url: info.url, size: info.size })
      return data
    } catch (e) {
      if ((e as Error).name === 'AbortError' || signal?.aborted) throw e
      console.warn('PDF: the loopback read failed, reading in chunks', e)  // e.g. a strict browser preview
    }
  }
  return readChunks(cluster, path, onProgress, signal)
}
