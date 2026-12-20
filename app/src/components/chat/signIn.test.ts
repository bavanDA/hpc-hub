import { describe, expect, it } from 'vitest'

import { goesToSignIn, needsLoginPrompt } from './signIn'

describe('goesToSignIn', () => {
  it('goes to the terminal once when the sign-in shows', () => {
    expect(goesToSignIn('a', null)).toBe(false)
    expect(goesToSignIn('a', false)).toBe(false)
    expect(goesToSignIn('a', true)).toBe(true)
    expect(goesToSignIn('a', true)).toBe(false)  // back in the chat while it is open: you stay
    expect(goesToSignIn('a', null)).toBe(false)  // not read yet after coming back: nothing changes
    expect(goesToSignIn('a', true)).toBe(false)
  })
  it('goes again for the next sign-in, and for each tab on its own', () => {
    expect(goesToSignIn('b', true)).toBe(true)
    expect(goesToSignIn('c', true)).toBe(true)
    expect(goesToSignIn('b', false)).toBe(false)
    expect(goesToSignIn('b', true)).toBe(true)
    expect(goesToSignIn('c', true)).toBe(false)
  })
})

describe('needsLoginPrompt', () => {
  it('flags an expired-login reply and stays active while the user keeps retrying', () => {
    const items = [
      { kind: 'user', id: 'u1', text: 'continue' },
      { kind: 'text', id: 'a1', text: 'Login reached its time limit · Please run /login' },
    ]
    expect(needsLoginPrompt(items)).toBe('a1')
    expect(needsLoginPrompt([...items, { kind: 'user', id: 'u2', text: 'run it again' }])).toBe('a1')
    expect(needsLoginPrompt([{ kind: 'note', id: 'n1', text: 'OAuth token has expired.' }])).toBe('n1')
  })

  it('clears once the agent replies normally, runs a tool, or takes a command', () => {
    expect(needsLoginPrompt([])).toBeNull()
    expect(needsLoginPrompt([
      { kind: 'text', id: 'a1', text: 'Login reached its time limit · Please run /login' },
      { kind: 'command', id: 'c1', text: '/login' },
    ])).toBeNull()
    expect(needsLoginPrompt([
      { kind: 'text', id: 'a1', text: 'Please run /login' },
      { kind: 'text', id: 'a2', text: 'Running the presentation now.' },
    ])).toBeNull()
    expect(needsLoginPrompt([
      { kind: 'text', id: 'a1', text: 'Please run /login' },
      { kind: 'tool', id: 't1' },
    ])).toBeNull()
  })
})
