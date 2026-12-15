import { describe, expect, it } from 'vitest'

import type { Transfer } from '../../types/files'
import { line } from './transferLine'

const base: Transfer = {
  id: '1', title: 'notes.pdf', how: 'laptop', done: 0, total: 0, status: '', finished: false, error: '',
}

describe('transferLine', () => {
  it('shows percent and byte counts when total is known', () => {
    expect(line({ ...base, done: 500_000, total: 1_000_000 })).toBe('50% · 500 kB of 1 MB')
  })

  it('caps percent at 100 and falls back to question mark without total', () => {
    expect(line({ ...base, done: 2048, total: 1024 })).toContain('100%')
    expect(line({ ...base, done: 1000, total: 0 })).toBe('1 kB of ?')
  })

  it('prefers an explicit status message', () => {
    expect(line({ ...base, done: 500, total: 1000, status: 'Done (1.0 KB)' })).toBe('Done (1.0 KB)')
  })
})
