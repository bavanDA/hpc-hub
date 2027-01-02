import { describe, expect, it } from 'vitest'

import { rowsIn, wheelRows } from './wholeRows'
import frame from './HistoryFrame.tsx?raw'
import view from './ReadingView.tsx?raw'

describe('the reading copy shows whole lines', () => {
  it('is as tall as the rows that fit, so the last line is never cut', () => {
    expect(rowsIn(500, 18)).toBe(27)
    expect(rowsIn(504, 18)).toBe(28)
    expect(rowsIn(10, 18)).toBe(3)
  })

  it('moves by whole rows and keeps what is left of a small turn', () => {
    expect(wheelRows(0, 100, 0, 18, 500)).toEqual({ rows: 5, left: 10 })
    expect(wheelRows(10, 8, 0, 18, 500)).toEqual({ rows: 1, left: 0 })
    expect(wheelRows(0, -5, 0, 18, 500)).toEqual({ rows: 0, left: -5 })
    expect(wheelRows(-17, -5, 0, 18, 500)).toEqual({ rows: -1, left: -4 })
  })

  it('turning round does not first use up what was left', () => {
    expect(wheelRows(17, -18, 0, 18, 500)).toEqual({ rows: -1, left: 0 })
  })

  it('reads a wheel that counts in lines or pages', () => {
    expect(wheelRows(0, 3, 1, 18, 500).rows).toBe(3)
    expect(wheelRows(0, 1, 2, 18, 504).rows).toBe(28)
  })

  it('is used by the copy, and a wheel beside it is handed on once', () => {
    expect(view).toContain('wheelRows(rest.current')
    expect(view).toContain("addEventListener('scrollend', snap)")
    expect(frame).not.toContain('scrollBy(')
  })
})
