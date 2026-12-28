// A menu opened from a row of a scrolling list is put at the top of the page (OnTop): inside the list, WebKitGTK (the
// Linux app) paints the list's scrollbar over the menu.
import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

vi.stubGlobal('window', { innerWidth: 1000, innerHeight: 800 })
vi.mock('./OnTop', () => ({ OnTop: ({ children }: { children: ReactNode }) => <main>{children}</main> }))

const { Popover } = await import('../terminals/Popover')
const sources = import.meta.glob<string>('../**/*.tsx', { query: '?raw', import: 'default', eager: true })

describe('a menu over a scrolling list', () => {
  it('has the session menu at the top of the page', () => {
    const html = renderToStaticMarkup(<Popover x={5} y={6} onClose={() => {}}><i>Rename</i></Popover>)
    expect(html).toMatch(/^<main><div style="left:5px;top:6px"[^>]*><i>Rename<\/i><\/div><\/main>$/)
  })

  it('has the rows\' other menus there too', () => {
    // from the element's start to its class: only menus that stand by themselves (fixed), not those under a button.
    // The menu bar's panels are in a layer of their own, which is put there as one
    const fixed = Object.entries(sources).filter(([path, text]) => !path.includes('.test.')
      && /role="menu"[^>]*?className="menu-in fixed/s.test(text.replaceAll('=>', '')))
    expect(fixed.map(([path]) => path).sort()).toEqual([
      '../app/menu/MenuBar.tsx', '../code/desktop/RunningMenu.tsx', '../jobs/RowMenu.tsx', '../projects/Menu.tsx'])
    for (const [path, text] of fixed.filter(([p]) => !p.includes('MenuBar'))) {
      expect(text, path).toMatch(/(<OnTop>|createPortal\()\s*<div ref=\{(menu|ref)\} role="menu"/)
    }
  })
})
