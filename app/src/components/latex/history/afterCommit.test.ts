import { describe, expect, it } from 'vitest'

import { afterCommit } from './afterCommit'

describe('"Commit first", then switch', () => {
  it('switches after the commit, and only once', () => {
    const after = afterCommit()
    after.wait('draft')
    expect(after.ended('made')).toBe('draft')
    expect(after.ended('made')).toBeNull()
  })

  it('switches when only files builds made were left to commit', () => {
    const after = afterCommit()
    after.wait('draft')
    expect(after.ended('nothing left')).toBe('draft')
    expect(after.ended('made')).toBeNull()
  })

  it('does not switch after a commit that failed, nor after a later one', () => {
    const after = afterCommit()
    after.wait('draft')
    expect(after.ended('failed')).toBeNull()
    expect(after.ended('made')).toBeNull()
  })

  it('a commit with no switch waiting switches nothing', () => {
    expect(afterCommit().ended('made')).toBeNull()
  })
})
