// The Queues tab's table has seven columns: it uses the window's whole width, the other tabs stay at 900 px
// (owner, 2026-12-16, with the table cut off and scrolling sideways: "display it in full size").
import { describe, expect, it } from 'vitest'

import page from './Usage.tsx?raw'

describe('Usage page width', () => {
  it('lets the Queues tab use the full width and keeps the others at 900 px', () => {
    expect(page).toMatch(/tab === 'load' \? '' : 'max-w-\[900px\]'/)
  })
})
