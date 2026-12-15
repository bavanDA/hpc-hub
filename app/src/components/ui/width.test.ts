import { describe, expect, it, vi } from 'vitest'

import pane from '../code/desktop/TreePane.tsx?raw'
import sidebar from '../Sidebar.tsx?raw'
import terminals from '../../pages/Terminals.tsx?raw'
import { ARM_MS, clampWidth, CODE_FILES, hoverArm, keyStep, saveWidth, savedWidth, SESSIONS, SIDEBAR } from './width'
import edge from './ResizeEdge.tsx?raw'

const store = (v: string | null) => ({ getItem: () => v })

// 2026-12-08 owner: the Code page's file panel, then the sidebar, should be resizable
describe('a side panel width', () => {
  it('starts at the usual width and remembers a dragged one', () => {
    expect(savedWidth(CODE_FILES, 1300, store(null))).toBe(260)
    expect(savedWidth(SIDEBAR, 1300, store(null))).toBe(220)
    expect(savedWidth(CODE_FILES, 1300, store('420'))).toBe(420)
    expect(savedWidth(CODE_FILES, 1300, store('junk'))).toBe(260)
    const kept: Record<string, string> = {}
    saveWidth(SIDEBAR, 333, { setItem: (k, v) => { kept[k] = v } })
    expect(kept).toEqual({ [SIDEBAR.key]: '333' })
    expect(SIDEBAR.key).not.toBe(CODE_FILES.key)
  })
  it('stays between the minimum and its share of the window', () => {
    expect(clampWidth(CODE_FILES, 50, 1300)).toBe(180)
    expect(clampWidth(CODE_FILES, 5000, 1300)).toBe(780)
    expect(clampWidth(SIDEBAR, 5000, 1300)).toBe(455)
    expect(clampWidth(SIDEBAR, 50, 1300)).toBe(170)
    expect(clampWidth(CODE_FILES, 300.4, 1300)).toBe(300)
    expect(clampWidth(CODE_FILES, 400, 250)).toBe(180)  // a tiny window still gets the minimum
    expect(savedWidth(CODE_FILES, 800, store('700'))).toBe(480)  // a width saved on a big screen fits a small one
  })
  it('arrow keys move it', () => {
    expect(keyStep('ArrowRight', false)).toBe(16)
    expect(keyStep('ArrowLeft', true)).toBe(-64)
    expect(keyStep('Enter', false)).toBe(0)
  })
  it('the edge drags, double-clicks back, and takes arrow keys', () => {
    expect(edge).toContain('role="separator"')
    expect(edge).toContain('cursor-col-resize')
    expect(edge).toContain('onDoubleClick={() => { if (armed) set(panel.usual) }}')
    expect(edge).toContain('onKeyDown')
  })
  // 2026-12-08 owner: only after resting on the edge for 0.5 s (first 3 s, then 1.5 s; 0.5 s on 2026-12-15) may it change and light up; no hint on hover
  it('wakes only after the pointer rests on it for half a second', () => {
    vi.useFakeTimers()
    const seen: boolean[] = []
    const arm = hoverArm((on) => seen.push(on))
    expect(ARM_MS).toBe(500)
    arm.enter(); vi.advanceTimersByTime(499)
    expect(seen).toEqual([])
    vi.advanceTimersByTime(1)
    expect(seen).toEqual([true])
    arm.leave()
    expect(seen).toEqual([true, false])
    arm.enter(); vi.advanceTimersByTime(300); arm.leave(); vi.advanceTimersByTime(5000)  // passing over it
    expect(seen).toEqual([true, false, false])
    vi.useRealTimers()
  })
  it('before that it is quiet: no hint, no highlight, no drag', () => {
    expect(edge).not.toContain("title={t('app.resize')}")
    expect(edge).not.toContain('hover:bg-accent')
    expect(edge).toContain("if (!armed) return")
    expect(edge).toContain("? 'cursor-col-resize after:absolute after:inset-y-0 after:left-[4px] after:w-[4px] after:bg-accent' : ''")
  })
  // 2026-12-15: the line that shows the edge is awake is 4 px, not 2, in the middle of the 12 px edge (4 + 4 + 4)
  it('shows a 4 px line once awake', () => {
    expect(edge).toContain('after:w-[4px]')
    expect(edge).not.toContain('after:w-[2px]')
  })
  // 2026-12-14: "I need to hover exactly over the vertical line to be able to see the width control"
  it('is 12 px wide to land on, 6 each side of the line', () => {
    expect(edge).toContain("className={`absolute inset-y-0 -right-[6px] z-10 w-[12px] outline-none ${armed || dragging")
    expect(edge).not.toContain('w-[6px]')
  })
  it('the Code files and the sidebar use it, with no fixed width', () => {
    expect(pane).not.toContain('w-[260px]')
    expect(pane).toContain('useWidth(CODE_FILES)')
    expect(sidebar).not.toContain('w-[220px]')
    expect(sidebar).toContain('useWidth(SIDEBAR)')
  })
  // 2026-12-12: "the two tabs that are open, I should be able to modify their width" (the Sessions list beside
  // the terminals)
  it('the Terminals page\'s Sessions list too, under its own key', () => {
    expect(savedWidth(SESSIONS, 1300, store(null))).toBe(290)
    expect(clampWidth(SESSIONS, 50, 1300)).toBe(220)
    expect(clampWidth(SESSIONS, 5000, 1300)).toBe(650)
    expect(new Set([SESSIONS.key, SIDEBAR.key, CODE_FILES.key]).size).toBe(3)
    expect(terminals).not.toContain('w-[290px]')
    expect(terminals).toContain('useWidth(SESSIONS)')
    expect(terminals).toContain("        <aside style={{ width }} className={`relative flex shrink-0 flex-col border-r border-line ${")
    expect(terminals).toContain('          {edge}')
  })
})
