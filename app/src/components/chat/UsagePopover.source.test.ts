// The Usage left pill's wiring, read from its source (these unit tests run without a page to draw in).
import { describe, expect, it } from 'vitest'

import { en } from '../../i18n'

import pill from './UsagePopover.tsx?raw'

describe('a click on Usage asks Claude Code for its numbers now', () => {
  // 2026-12-16: "my current usage is showing wrong in claude, when I click on it should run usage command"
  it('opening the chat reads the records only; the click and Refresh ask fresh', () => {
    expect(pill).toContain("call<UsageReport>('chat.agent_usage', { cluster, fresh })")
    expect(pill).toContain('useEffect(() => { setData(null); refresh(false) }, [refresh])')
    expect(pill).toContain('onClick={() => { if (!open) refresh(true); setOpen(!open) }}')
    expect(pill).toContain('onClick={() => refresh(true)} disabled={loading}')
  })

  it('a slower earlier answer never replaces the fresh one', () => {
    expect(pill).toContain('.then((r) => { if (ask === latest.current) setData(r) })')
  })

  it('says the click asks Claude Code', () => {
    expect(en.terminals.chat.usage.footer).toContain('Opening this asks Claude Code for its numbers now.')
  })
})
