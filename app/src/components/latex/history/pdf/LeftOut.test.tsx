import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const built = { data: null as Uint8Array | null, error: '', note: '', seconds: 40, cached: false, started: 0, retry: () => {} }
vi.mock('./useBuilt', () => ({ useBuilt: () => built }))
vi.mock('./Pages', () => ({ Pages: () => <i>pages</i> }))

const { Built } = await import('./Built')
const { Side } = await import('./Side')

const where = { cluster: 'wulver', folder: '/p' }
const redBlue = () => renderToStaticMarkup(<Built where={where} main="/p/a.tex" clusterName="Wulver" version="" against="abc"
  guard={() => {}} zoom={1} what="x" />)
const side = () => renderToStaticMarkup(<Side where={where} main="/p/a.tex" clusterName="Wulver" current={null} from="abc"
  to="def" zoom={1} guard={() => {}} />)
const NOTE = 'Files that git ignores were left out'

describe('a PDF made without some files', () => {
  beforeEach(() => { built.data = new Uint8Array(1); built.note = NOTE })
  afterEach(() => { built.data = null; built.note = ''; built.cached = false })

  it.each([false, true])('says so beside it, kept from before: %s', (cached) => {
    built.cached = cached
    for (const out of [redBlue(), side()]) {
      expect(out).toContain(NOTE)
      expect(out).toContain('pages')
    }
  })

  it('a whole one says nothing', () => {
    built.note = ''
    for (const out of [redBlue(), side()]) expect(out).not.toContain('role="status"')
  })
})
