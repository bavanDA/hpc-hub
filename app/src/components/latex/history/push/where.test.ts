import { describe, expect, it } from 'vitest'

import { pushWhere } from './where'

describe('pushWhere', () => {
  it('reads the two branches of a push that asks where it goes', () => {
    expect(pushWhere('push-where', { branch: 'work', target: 'main', remote: 'origin' })).toEqual({ branch: 'work', target: 'main' })
  })
  it('is null for another error, or details that are not there', () => {
    expect(pushWhere('github-auth', { branch: 'work', target: 'main' })).toBeNull()
    expect(pushWhere('push-where', null)).toBeNull()
    expect(pushWhere('push-where', { branch: 'work' })).toBeNull()
  })
})
