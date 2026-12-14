import { call } from '../../rpc'

type Chunk = { data: string; total: number }
type FileUrl = { url: string; size: number; mtime: number }
type Cached = { data: Uint8Array; size: number; mtime: number }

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
    // Demo mode or older backend without latex.file_url falls back to chunked base64; real read errors propagate.
    const msg = (e as Error).message || ''
    if (!/unknown|no method|not found|demo/i.test(msg)) throw e
  }
  if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
  if (info?.url) {
    const hit = CACHE.get(key)
    if (hit && hit.size === info.size && hit.mtime === info.mtime) {
      CACHE.delete(key)
      CACHE.set(key, hit)
      onProgress?.(1)
      return hit.data
    }
    try {
      const data = await fetchBinary(info.url, info.size, onProgress, signal)
      remember(key, { data, size: info.size, mtime: info.mtime })
      return data
    } catch (e) {
      if ((e as Error).name === 'AbortError' || signal?.aborted) throw e
      // Loopback blocked (e.g. strict browser preview): fall back to RPC chunks
    }
  }
  return readChunks(cluster, path, onProgress, signal)
}
