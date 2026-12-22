// The Usage left pill's wiring, read from its source (these unit tests run without a page to draw in).
import { describe, expect, it } from 'vitest'

import chat from './ChatView.tsx?raw'
import { AGY_COMMANDS, CODEX_COMMANDS, CURSOR_COMMANDS, needsTerminal, opensUsage } from './model'
import pill from './UsagePopover.tsx?raw'
import { buttonWindow, cardPlace, windowNow } from './usageTimes'

describe('the Usage card', () => {
  // 2026-12-16: "my current usage is showing wrong in claude, when I click on it should run usage command"
  it('opening the chat reads the saved numbers only; the click, /usage and Refresh ask now', () => {
    expect(pill).toContain('void readUsage(cluster, agentId, false)\n    const again = setInterval(')
    expect(pill).toContain('const show = useCallback(() => { setOpen(true); refresh() }, [refresh])')
    expect(pill).toContain('onClick={() => { if (open) close(); else show() }}')
    expect(pill).toContain('onClick={refresh} disabled={loading}')
    expect(chat).toContain('if (tab.cluster && opensUsage(msg, agent.commands)) { setUsageAsked((n) => n + 1);')
  })

  it('/usage opens the card for the agents it can read, on its own only', () => {
    expect(['/usage', ' /usage '].map((x) => opensUsage(x))).toEqual([true, true])
    expect(opensUsage('/usage', CODEX_COMMANDS) && opensUsage('/usage', AGY_COMMANDS)).toBe(true)
    expect(opensUsage('/usage', CURSOR_COMMANDS)).toBe(false)  // Cursor's numbers show only in its terminal
    expect(needsTerminal('/usage', CURSOR_COMMANDS)).toBe(true)
    expect(['/usage now', '/cost', 'what is /usage?'].map((x) => opensUsage(x))).toEqual([false, false, false])
  })

  it('stays inside a low or narrow window', () => {
    expect(cardPlace({ bottom: 150, right: 780 }, { width: 800, height: 600 })).toEqual({ width: 380, maxHeight: 436, right: 0 })
    expect(cardPlace({ bottom: 150, right: 300 }, { width: 800, height: 600 }).right).toBe(-88)  // 8 px from the left
    expect(cardPlace({ bottom: 90, right: 290 }, { width: 300, height: 700 })).toMatchObject({ width: 284, right: -2 })
  })

  it('a number read before its limit reset no longer counts', () => {
    const now = Date.now() / 1000
    const w = { label: '5-hour', left: 3, reset_since: false }
    expect(windowNow({ ...w, resets_at: now - 5 }).reset_since).toBe(true)
    expect(windowNow({ ...w, resets_at: now + 500 }).reset_since).toBe(false)
    expect(windowNow({ ...w, resets_at: 0 }).reset_since).toBe(false)
  })

  it('header button shows the lowest remaining active window, not a fuller weekly window', () => {
    const w = (label: string, left: number, reset_since = false) =>
      ({ label, left, resets_at: 0, reset_since })
    expect(pill).toContain('const primary = buttonWindow(mine?.windows.map(windowNow))')
    expect(buttonWindow([w('Weekly', 99), w('5-hour', 0)])?.left).toBe(0)
    expect(buttonWindow([w('Weekly', 20), w('5-hour', 80)])?.left).toBe(20)
    expect(buttonWindow([w('Weekly', 99), w('5-hour', 0, true)])?.left).toBe(99)
    expect(buttonWindow([w('Weekly', 99, true), w('5-hour', 0, true)])?.reset_since).toBe(true)
    expect(buttonWindow([])).toBeUndefined()
  })
})
