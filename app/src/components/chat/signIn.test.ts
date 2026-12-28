import { describe, expect, it } from 'vitest'

import { items } from './model'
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
  const expired = { kind: 'text', id: 'a1', text: 'Login expired · Please run /login', signIn: true }

  it('goes by the mark on the reply, and stays while you keep trying', () => {
    const chat = [{ kind: 'user', id: 'u1' }, expired]
    expect(needsLoginPrompt('claude', chat)).toBe('a1')
    expect(needsLoginPrompt('claude', [...chat, { kind: 'user', id: 'u2' }])).toBe('a1')
  })

  it('never goes by the words of a reply', () => {
    for (const text of ['Login expired · Please run /login', 'I updated the README: if the CLI says so, please run /login and retry.',
      'Your test fails because the OAuth token has expired in the fixture.']) {
      expect(needsLoginPrompt('claude', [{ kind: 'text', id: 'a1', text } as { kind: string; id: string }])).toBeNull()
    }
  })

  it('is for Claude only: the other agents have no /login', () => {
    for (const agent of ['codex', 'agy', 'cursor']) expect(needsLoginPrompt(agent, [expired])).toBeNull()
  })

  it('goes once Claude replies, runs a tool or takes a command', () => {
    expect(needsLoginPrompt('claude', [])).toBeNull()
    for (const kind of ['text', 'tool', 'command', 'note']) {
      expect(needsLoginPrompt('claude', [expired, { kind, id: 'x' }])).toBeNull()
    }
  })

  it('reads the mark through the view\'s items, and only there', () => {
    const at = (signIn?: boolean) => items([{ kind: 'text', id: 'a1', text: 'Login expired', ...(signIn ? { signIn } : {}) }])
    expect(needsLoginPrompt('claude', at(true))).toBe('a1')
    expect(needsLoginPrompt('claude', at())).toBeNull()
    expect(at()[0]).not.toHaveProperty('signIn')
  })
})
