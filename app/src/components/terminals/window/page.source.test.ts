// The tab window's page, read from the source (it needs a window of the desktop app to run).
import { describe, expect, it } from 'vitest'

import page from './TabWindowPage.tsx?raw'

// 2026-12-10, tried on Windows: the tab window kept Frost while the main window turned Light
describe('a tab window', () => {
  it('follows the theme picked in the main window while it is open', () => {
    expect(page).toContain("import { followAppearance, setAppearance } from '../../../theme'")
    expect(page).toContain("    const stops = [followAppearance(), followFonts(), followProfiles()]")
    expect(page).toContain("    return () => stops.forEach((stop) => stop())")
    expect(page.indexOf("return () => stops")).toBeLessThan(page.indexOf("  }, [spec])"))  // the effect's own cleanup
  })
})
