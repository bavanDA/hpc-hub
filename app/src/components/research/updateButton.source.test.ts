// A newer version on a Tools row (2026-12-16, the owner: "add update box to tools as well", "if a new version comes
// up it should have option to show the update"). tools.research says it in each row's update; the row then shows
// Update to <version>, which opens the update in a terminal, like Install.
import { describe, expect, it } from 'vitest'

import sheet from './ResearchSheet.tsx?raw'

describe('tools row Update button', () => {
  it('shows for an agent, gh and uv with a newer version, and runs their own update in a terminal', () => {
    expect(sheet).toMatch(/update\(a\.update, 'tools\.agent_update', \{ agent: a\.id \}\)/)
    expect(sheet).toMatch(/update\(d\.gh\.update, 'tools\.tool_update', \{ tool: 'gh' \}\)/)
    expect(sheet).toMatch(/update\(d\.uv\.update, 'tools\.tool_update', \{ tool: 'uv' \}\)/)
    // no newer version: updateTo gives "", so no button
    expect(sheet).toMatch(/updateTo\(version\)\s*&& btn\(updateTo\(version\), \(\) => terminal\(method, params\)\)/)
  })
})
