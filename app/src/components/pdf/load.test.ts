// A PDF's bytes: the fast loopback path when it works, else the chunked reading. Any failure of the fast path falls
// back, on the desktop and on the phone (review of #11: an error on the phone's loopback broke the PDF view).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { readFile } from './load'

const calls = vi.hoisted(() => ({ fn: vi.fn() }))
vi.mock('../../rpc', () => ({ call: calls.fn, on: () => () => {} }))

const PATH = '/home/jdoe/paper.pdf'
const BYTES = new TextEncoder().encode('%PDF-1.7\nhello\n')
const b64 = (b: Uint8Array) => btoa(String.fromCharCode(...b))
let fetched: string[] = []
let n = 0

function backend(fileUrl: () => unknown) {
  calls.fn.mockImplementation(async (method: string) => {
    if (method === 'latex.file_url') return fileUrl()
    if (method === 'latex.chunk') return { data: b64(BYTES), total: BYTES.length }
    throw new Error(`unexpected ${method}`)
  })
}

const chunked = () => calls.fn.mock.calls.filter(([m]) => m === 'latex.chunk').length

beforeEach(() => {
  calls.fn.mockReset()
  fetched = []
  n += 1  // a path of its own per test: load.ts keeps what it read
  vi.spyOn(console, 'warn').mockImplementation(() => {})
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    fetched.push(url)
    return new Response(BYTES.slice(), { status: 200 })
  }))
})
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('readFile', () => {
  it.each([
    'Could not read file',
    'Connection refused',
    'loopback is not reachable on this phone',
  ])('reads in chunks when the fast path fails (%s)', async (why) => {
    backend(() => { throw new Error(why) })
    expect(await readFile('wulver', `${PATH}${n}`)).toEqual(BYTES)
    expect(chunked()).toBe(1)
    expect(console.warn).toHaveBeenCalled()
  })

  it('reads in chunks when the loopback fetch fails', async () => {
    backend(() => ({ url: 'http://127.0.0.1:9/pdf/ab.pdf', size: BYTES.length, mtime: 1 }))
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    expect(await readFile('wulver', `${PATH}${n}`)).toEqual(BYTES)
    expect(chunked()).toBe(1)
  })

  it('reads a file too big for the cache (no url) in chunks, without a fetch', async () => {
    backend(() => ({ url: '', size: 300 * 1024 * 1024, mtime: 1 }))
    expect(await readFile('wulver', `${PATH}${n}`)).toEqual(BYTES)
    expect(chunked()).toBe(1)
    expect(fetched).toEqual([])
  })

  it('reads over the loopback when it works, and again only when the backend read the file again', async () => {
    const path = `${PATH}${n}`
    let url = 'http://127.0.0.1:9/pdf/aa.pdf'
    backend(() => ({ url, size: BYTES.length, mtime: 1 }))
    expect(await readFile('wulver', path)).toEqual(BYTES)
    expect(await readFile('wulver', path)).toEqual(BYTES)
    expect(fetched).toEqual([url])
    url = 'http://127.0.0.1:9/pdf/bb.pdf'  // written again within the same second, same size and mtime
    await readFile('wulver', path)
    expect(fetched).toEqual(['http://127.0.0.1:9/pdf/aa.pdf', url])
    expect(chunked()).toBe(0)
  })
})
