// 2026-12-13 owner, of an .html file Claude Code wrote: "It should have option to click and show preview as well".
// A page shows drawn in a frame that runs nothing, or as its text; Markdown drawn too; chat paths of these show first.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { FileData } from '../../types/files'
import { fileKind, previewable } from './fileKind'
import { PagePreview } from './PagePreview'
import view from './ChatView.tsx?raw'
import whole from './FileView.tsx?raw'
import terminal from '../terminals/TerminalView.tsx?raw'

const PAGE = '<!doctype html><h1>Report</h1><script>alert("hi")</script><p>a & b "quoted"</p>'
const data = (text: string, cut = false): FileData => ({ kind: 'text', mime: 'text/plain', size: text.length, text, cut })
const none = () => {}
const page = (source: boolean, text = PAGE, cut = false) => renderToStaticMarkup(<PagePreview kind="html"
  cluster="wulver" path="/home/jdoe/proj/notes/report.html" name="report.html" data={data(text, cut)} source={source}
  onSource={none} />)

describe('a web page in the file viewer', () => {
  it('shows in a frame with sandbox "" (no scripts, forms, pop-ups or same origin), the file as its srcdoc', () => {
    const html = page(false)
    const frame = html.match(/<iframe[^>]*>/)![0]
    expect(frame).toMatch(/ sandbox=""/)
    expect(frame).not.toMatch(/allow-/)
    const doc = frame.match(/srcDoc="([^"]*)"/)![1]
    const el = doc.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&amp;/g, '&')
    expect(el).toBe(PAGE)
    expect(html).toContain("Scripts don&#x27;t run in this preview.")
  })
  it('Preview | Source: Source shows the text, no frame and no note', () => {
    const html = page(true)
    expect(html).not.toContain('<iframe')
    expect(html).toContain('&lt;h1&gt;Report&lt;/h1&gt;')
    expect(html).not.toContain("Scripts don&#x27;t run")
    expect(html).toMatch(/<button aria-pressed="true"[^>]*>Source<\/button>/)
    expect(page(false)).toMatch(/<button aria-pressed="true"[^>]*>Preview<\/button>/)
    expect(page(false)).toMatch(/role="group" aria-label="Show as"/)
  })
  it('a page past the size limit says only its start shows', () => {
    expect(page(false, PAGE, true)).toContain('Only the start of the file shows here.')
    expect(page(false)).not.toContain('Only the start')
  })
  it('Markdown is drawn (no frame), with the same switch', () => {
    const html = renderToStaticMarkup(<PagePreview kind="md" cluster="wulver" path="/home/jdoe/notes/plan.md"
      name="plan.md" data={data('# Plan')} source={false} onSource={none} />)
    expect(html).not.toContain('<iframe')
    expect(html).toContain('>Preview</button>')
  })
  it('the viewer picks it by the name, and keeps its switch while it shows', () => {
    expect(whole).toContain("if ((kind === 'html' || kind === 'md') && got.data.kind === 'text')")
    expect(whole).toContain('source={source}\n      onSource={setSource}')
    expect(whole).toContain("{onFolder && <IconButton icon={FolderOpen} label={t('terminals.chat.file.inFiles')}")
  })
})

describe('which files show first', () => {
  it('pages, Markdown, PDFs and pictures', () => {
    expect(['a.html', 'b.HTM', 'c.md', 'd.markdown', 'e.pdf', 'f.png', 'g.JPG', 'h.svg'].every(previewable)).toBe(true)
    expect(['a.py', 'b.txt', 'c.html.bak', 'Makefile', 'notes'].some(previewable)).toBe(false)
    expect(fileKind('/home/jdoe/proj/notes/report.html')).toBe('html')
  })
  it('a chat reply path of those opens the viewer (not at a line), others go to Code as before', () => {
    expect(view).toContain('previewable(s.path) && !s.line ? setViewing : undefined')
  })
  it("a Terminal tab's clicked path opens over the tab, on the tab's cluster, with Open in Code and its folder", () => {
    expect(terminal).toContain("onPathClick(tab.key, (path) => { void openSpot(tab.cluster, '', { path }, go, toast, setViewing) })")
    expect(terminal).toContain("go('code', { cluster: tab.cluster, path: viewing })")
    expect(terminal).toContain("go('files', { cluster: tab.cluster, path: parent(viewing) })")
  })
})
