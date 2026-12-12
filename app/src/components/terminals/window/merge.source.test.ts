// The wiring of a tab window dragged back (window/merge.ts), read from the source: it needs two windows to run.
import { describe, expect, it } from 'vitest'

import strip from '../TabStrip.tsx?raw'
import grip from './Grip.tsx?raw'
import page from './TabWindowPage.tsx?raw'
import out from './tabWindow.ts?raw'

// 2026-12-10: "if I drag window inside hpc-hub, it needs to show that it is about to merge"
describe('a tab window dragged back onto the main window', () => {
  it('is dragged by its grip, which the page shows above the tab', () => {
    expect(page).toContain("          <Grip title={spec?.title ?? tab?.title ?? ''} />")
    expect(grip).toContain("        e.currentTarget.setPointerCapture(e.pointerId)")
    expect(grip).toContain("        await getCurrentWindow().setPosition(new LogicalPosition(at.x, at.y))")
  })

  it('tells the main window where the pointer is, moving and let go', () => {
    expect(grip).toContain("        void say('move', e.screenX, e.screenY).catch(noted('Could not tell the main window about a drag'))")
    expect(grip).toContain("        void say('drop', e.screenX, e.screenY).catch(noted('Could not tell the main window about a drop'))")
  })

  it('the main window listens from the first tab moved out', () => {
    expect(out).toContain('  void hearDrags().catch(noted("Could not listen for a tab window\'s drag"))')
  })

  it('both windows say the tab is about to go back', () => {
    expect(grip).toContain("{over ? t('terminals.window.dropIn') : t('terminals.window.grip', { title })}")
    expect(strip).toContain("border-accent bg-window/90 text-sm\">{t('terminals.window.dropHere')}</div>")
    expect(strip).toContain("    const stop = stripIs(() => {")
  })
})
