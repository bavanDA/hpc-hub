// A newer version on a Tools row: tools.research says it in each row's update; the row then shows Update to <version>,
// which updates it in the row itself.
import { describe, expect, it } from 'vitest'

import sheet from './ResearchSheet.tsx?raw'

describe('tools row Update button', () => {
  it('shows for an agent, gh and uv with a newer version, and opens no terminal', () => {
    for (const row of ['update={a.update}', 'update={d.gh.update}', 'update={d.uv.update}']) expect(sheet).toContain(row)
    expect(sheet).toContain("{update && button(updateTo(update), 'update')}")
    expect(sheet).not.toMatch(/openTmux|go\('terminals'\)/)
  })
})
