import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { AlertDialog } from './AlertDialog'
import { Confirm } from '../e/Confirm'
import { EDialog } from '../e/EDialog'
import toasts from '../toast.tsx?raw'

vi.mock('./OnTop', () => ({ OnTop: ({ children }: { children: unknown }) => children }))

// 2026-12-11 owner's screenshot: "Delete <a long file name>?" ran out of the window's side
describe('a long file name stays inside the window', () => {
  const name = 'a_very_long_file_name_with_no_space_in_it_at_all_so_it_can_not_wrap.pdf'
  const title = `Delete ${name}?`
  const none = () => {}
  const head = (html: string) => html.match(/<h2[^>]*>/)?.[0] ?? ''
  it('in the question before a delete, its title and its text', () => {
    const html = renderToStaticMarkup(<AlertDialog title={title} keep="Keep" act="Delete" onAct={none} onClose={none}><p>{name}</p></AlertDialog>)
    expect(head(html)).toContain('[overflow-wrap:anywhere]')
    expect(html.match(/\[overflow-wrap:anywhere\]/g)).toHaveLength(2)
  })
  it('in the other windows with a title that wraps', () => {
    expect(head(renderToStaticMarkup(<Confirm title={title} keep="Keep" act="Delete" onAct={none} onClose={none} />))).toContain('[overflow-wrap:anywhere]')
    expect(head(renderToStaticMarkup(<EDialog title={title} onClose={none}>x</EDialog>))).toContain('[overflow-wrap:anywhere]')
  })
  it('in the line at the bottom that says what was done', () => {
    expect(toasts).toMatch(/\[overflow-wrap:anywhere\]">\{t\.text\}/)
  })
})
