// 2026-12-13 report: a chat tab showing its terminal had no folder link in its title, so the files couldn't be opened.
import { describe, expect, it, vi } from 'vitest'

vi.mock('../../rpc', () => ({ call: vi.fn() }))  // rpc.ts needs the window

import type { Listing } from '../../types/terminals'
import title from './ChatTitle.tsx?raw'
import { sessionPath } from './sessionPath'

const listing = (sessions: { name: string; path: string }[]) => ({ sessions } as unknown as Listing)

describe('the folder of a chat with nothing read from it yet', () => {
  it('is its session\'s folder in the list', () => {
    const l = listing([{ name: 'hpchub-claude-1-a', path: '/home/jdoe/proj' }, { name: 'build', path: '/tmp' }])
    expect(sessionPath(l, 'hpchub-claude-1-a')).toBe('/home/jdoe/proj')
  })

  it('is none when the session is not listed or the list did not come', () => {
    expect(sessionPath(listing([{ name: 'build', path: '/tmp' }]), 'hpchub-claude-1-a')).toBe('')
    expect(sessionPath(null, 'hpchub-claude-1-a')).toBe('')
  })

  it('is what the title links to, the chat\'s own folder first', () => {
    expect(title).toMatch(/const folder = useSessionPath\(tab, cwd\)/)
    expect(title).toMatch(/go\('code', \{ cluster: tab\.cluster, folder \}\)/)
  })
})
