// 2026-12-01: main.pdf, opened from the Code page, showed as an empty read-only text ("Not a text file"); then the
// owner asked to see it in the page itself, not in a window over it.
import { describe, expect, it, vi } from 'vitest'

import { kindOf } from '../components/files/format'
import { getFile, openFile, reloadFile, viewerSeen } from '../components/code/store'
import pane from '../components/code/desktop/EditorPane.tsx?raw'
import code from './Code.tsx?raw'

const calls = vi.hoisted(() => [] as string[])
vi.mock('../rpc', () => ({ call: vi.fn(async (m: string) => { calls.push(m); return {} }), on: () => () => {} }))

describe('the Code page shows PDFs in a tab of their own', () => {
  it('tells a file kind by its name', () => {
    expect(kindOf('/home/jdoe/survey/main.pdf')).toBe('pdf')
    expect(kindOf('MAIN.PDF')).toBe('pdf')
    expect(kindOf('plot.png')).toBe('image')
    expect(kindOf('main.tex')).toBe('code')
  })

  it('opens a PDF as a viewer tab without asking the editor for its text', async () => {
    await openFile('wulver', '/home/jdoe/survey/main.pdf')
    const f = getFile('wulver:/home/jdoe/survey/main.pdf')
    expect(f?.viewer).toBe('pdf')
    expect(f?.loading).toBe(false)
    expect(calls).not.toContain('code.open')  // that answered "Not a text file"
    await reloadFile(f!.key)
    expect(getFile(f!.key)?.version).toBe(f!.version + 1)  // Reload reads the PDF again
    expect(calls).not.toContain('code.open')
  })

  // 2026-12-01: the watch saw a PDF tab's empty sha as a change every 10 s, and the PDF was read and drawn again
  it('draws a PDF again only when the file on the cluster really changed', async () => {
    await openFile('wulver', '/home/jdoe/survey/fig.pdf')
    const key = 'wulver:/home/jdoe/survey/fig.pdf'
    const v = getFile(key)!.version
    expect(viewerSeen(key, 'sha-a')).toBe(false)  // the first look only notes it
    expect(viewerSeen(key, 'sha-a')).toBe(false)  // the same file: nothing to draw
    expect(getFile(key)!.version).toBe(v)
    expect(viewerSeen(key, 'sha-b')).toBe(true)  // LaTeX rebuilt it: draw the new one
    expect(getFile(key)!.version).toBe(v + 1)
    expect(viewerSeen('wulver:/home/jdoe/notes.txt', 'sha-c')).toBe(false)  // not a viewer tab: not this path
  })

  it('draws the PDF viewer in the tab, with no window over the page', () => {
    expect(pane).toContain("file.viewer === 'pdf'")
    expect(pane).toContain('<PdfTab key=')
    expect(code).not.toContain('PdfDialog')
    expect(code).toContain('!file.viewer && (')  // no "Read-only" note over a PDF
  })
})
