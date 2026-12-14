import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { AgentsAtWork } from './AgentsAtWork'
import { FileChip } from './FileChip'
import view from './ChatView.tsx?raw'
import whole from './FileView.tsx?raw'

vi.mock('../app/platform', () => ({ inTauri: false }))
const none = () => {}

// 2026-12-11 owner: "show uploading percent, when I click on it, I should be able to see the pdf"
describe('a pasted file above the box', () => {
  it('says how much of it has gone up, and opens only once it is there', () => {
    const html = renderToStaticMarkup(<FileChip name="paper.pdf" busy percent={42} onOpen={none} onRemove={none} />)
    expect(html).toContain('42%')
    expect(html).toMatch(/role="progressbar"[^>]*aria-valuenow="42"[^>]*style="width:42%"/)
    expect(html).not.toContain('Open paper.pdf')
    expect(html).toContain('aria-label="Remove paper.pdf"')
  })
  it('then is a button that shows it, with no percentage', () => {
    const html = renderToStaticMarkup(<FileChip name="paper.pdf" percent={99} onOpen={none} onRemove={none} />)
    expect(html).toMatch(/<button[^>]*aria-label="Open paper\.pdf"/)
    expect(html).not.toContain('%')
  })
  it('shows over the chat, before sending and after, and a PDF as its pages', () => {
    expect(view).toContain('onOpen={() => setViewing(x.path)}')
    expect(view).toContain('onOpen={() => view(path)}')
    expect(view).toContain('<View.Provider value={setViewing}>')
    expect(view).toContain("useBack(() => setViewing(null), !!viewing)")  // Android's Back closes it
    expect(whole).toContain("fileKind(path) === 'pdf' ? <PdfPreview")
    expect(whole).toContain('useEscape(onClose)')
  })
  it('the percentage comes for this file only', () => {
    expect(view).toContain("useEvent<{ id: string; percent: number }>('paste-progress'")
    expect(view).toContain('pasteId(x.id) === p.id ? { ...x, percent: p.percent } : x')
  })
})

// 2026-12-11 owner: "in chats we don't show the agents that are working"
describe("Claude's agents at work", () => {
  const two = [{ kind: 'fork', task: 'Reading the timings', time: '1m 37s', tokens: '↓ 64.5k tokens' },
    { kind: 'Explore', task: '', time: '', tokens: '' }]
  it('are counted and listed with their time and tokens', () => {
    const html = renderToStaticMarkup(<AgentsAtWork agents={two} />)
    expect(html).toContain('2 agents working')
    expect(html).toContain('Reading the timings')
    expect(html).toContain('1m 37s · ↓ 64.5k tokens')
    expect(html).toContain('>Explore<')  // one with no task named: its kind
    expect(renderToStaticMarkup(<AgentsAtWork agents={two.slice(0, 1)} />)).toContain('1 agent working')
  })
  it('take no room when there are none, or the cluster says nothing of them', () => {
    expect(renderToStaticMarkup(<AgentsAtWork agents={[]} />)).toBe('')
    expect(renderToStaticMarkup(<AgentsAtWork agents={undefined} />)).toBe('')
    expect(view).toContain('<AgentsAtWork agents={screen?.agents} phone={phone} />')
  })
})
