// GitHub's row: gh's own sign-in is the button; a token, for those who want gh to get less, is in the row's menu.
// Read from the source: these unit tests run without a page.
import { describe, expect, it } from 'vitest'

import sheet from './ResearchSheet.tsx?raw'

describe('GitHub sign-in', () => {
  it("has gh's own sign-in as the row's button", () => {
    expect(sheet).toMatch(/tool="gh"[\s\S]*?signIn=\{d\.gh\.installed && !d\.gh\.signed_in\}/)
  })

  it('keeps the token in the menu while signed out', () => {
    expect(sheet).toMatch(/!d\.gh\.signed_in\s*\? \[\{ label: t\('terminals\.research\.work\.withToken'\)/)
    expect(sheet).toContain("open === 'token' && <GhTokenDialog")
  })
})
