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
      expect(text, path).toMatch(/useMenuFocus\(.*, menu, .*, button\)/)
      expect(text, path).toMatch(/(<OnTop>|createPortal\()\s*<div ref=\{(menu|ref)\} role="menu"/)
    }
  })

  it('takes the focus in the session and terminal menus as well', () => {
    expect(sources['../terminals/Popover.tsx']).toMatch(/useMenuFocus\(true, ref, onClose, opener\)/)
    expect(sources['../terminals/SessionMenu.tsx']).toMatch(/<Popover [^\n]*opener=\{button\}>/)
  })

  it('has the terminal menu only while its tab shows, and anew for each right-click', () => {
    const text = sources['../terminals/TerminalView.tsx']
    expect(text).toMatch(/if \(menu && !shown\) setMenu\(null\)/)
    expect(text).toMatch(/\{menu && shown && \(\s*<Popover key=\{`\$\{menu\.x\},\$\{menu\.y\}`\}/)
  })

  it('closes a menu on Escape before the window under it hears of the key', () => {
    // the focus is in the menu: Escape comes from inside it, which a click there must not do
    const text = sources['../projects/Menu.tsx']
    const close = text.slice(text.indexOf('const close ='), text.indexOf('const events'))
    expect(close.indexOf('stopPropagation()')).toBeGreaterThan(0)
    expect(close.indexOf('setOpen(false)')).toBeLessThan(close.indexOf('.contains(e.target)'))
  })

  it('closes a menu when its own list scrolls (useMenuFocus), not when a terminal prints', () => {
    expect(sources['../projects/Menu.tsx'].match(/const events = .*?as const/)?.[0]).toBe("const events = ['mousedown', 'keydown', 'resize'] as const")
  })
})
