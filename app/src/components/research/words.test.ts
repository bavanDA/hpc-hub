import { describe, expect, it } from 'vitest'

import type { AgentTool } from '../../types/research'
import { agentLine, checkedWords, condaLine, ghLine, gitLine, leanLine, updateTo, uvLine, globusLine } from './words'

const gh = { installed: true, path: '/home/jdoe/.local/bin/gh', version: '2.96.0', signed_in: true, user: 'jdoe',
  host: 'github.com', update: '' }
const agent = (over: Partial<AgentTool>): AgentTool => ({ id: 'claude', name: 'Claude', command: 'claude',
  installed: true, native: true, version: '2.1.333', update: '', signed_in: true, chats: 128, can_uninstall: true,
  can_sign_out: true, layout: { program: [], signin: [], chats: '~/.claude/projects', stays: '', logout: '' },
  ...over })

describe('what the Tools rows say', () => {
  it('says who is signed in to GitHub', () => {
    expect(ghLine(gh)).toEqual({ dot: 'ok', text: 'Signed in as ', strong: '@jdoe', after: ' · gh 2.96.0' })
    expect(ghLine({ ...gh, signed_in: false, user: '' })).toEqual({ dot: 'warn',
      text: 'Installed (gh 2.96.0) · Not signed in' })
    expect(ghLine({ ...gh, installed: false }).dot).toBe('off')
  })

  it('asks for both a git name and email', () => {
    expect(gitLine({ name: 'Jane Doe', email: 'j@example.org', installed: true }))
      .toEqual({ dot: 'ok', text: '', strong: 'Jane Doe', after: ' · j@example.org' })
    expect(gitLine({ name: 'Jane Doe', email: '', installed: true }).text).toBe('Jane Doe · No email. Commits need both.')
    expect(gitLine({ name: '', email: '', installed: true }).text).toBe('Not set. Commits need a name and email.')
  })

  it('names versions', () => {
    expect(leanLine({ installed: true, version: '4.36.0', elan: '4.2.4', toolchain: '' }).text)
      .toBe('Lean 4.36.0 with elan 4.2.4')
    expect(uvLine({ installed: true, version: '0.11.4', update: '' }).text).toBe('uv 0.11.4 · fast Python packages and environments')
    expect(condaLine({ found: ['micromamba 2.8.1'], home: '~/micromamba', modules: ['Miniforge3'] }).text)
      .toBe('micromamba 2.8.1 in your home · Miniforge3 module')
    expect(condaLine({ found: [], home: '', modules: [] })).toEqual({ dot: 'off', text: 'Not found' })
  })

  it('says each agent\'s state and its chats', () => {
    expect(agentLine(agent({}))).toEqual({ dot: 'ok', text: 'Signed in · 2.1.333 · 128 chats' })
    expect(agentLine(agent({ signed_in: false, chats: 1 })).text).toBe('Installed 2.1.333 · Not signed in · 1 chat')
    expect(agentLine(agent({ installed: false, chats: 4 })).text).toBe('Not installed · 4 chats kept')
  })

  it('offers a newer version as an Update button, and none when there is none', () => {
    expect(updateTo('2.1.348')).toBe('Update to 2.1.348')
    expect(updateTo('2026.12.15')).toBe('Update to 2026.12.15')
    expect(updateTo('')).toBe('')
  })

  it('uses no long dashes', () => {
    const all = [ghLine(gh), gitLine({ name: '', email: '', installed: true }), agentLine(agent({ installed: false })),
      checkedWords(0, 7200)].map((l) => JSON.stringify(l)).join(' ')
    expect(all).not.toMatch(/[–—]/)
  })

  it('says when it last looked', () => {
    expect(checkedWords(1000, 1030)).toBe('Checked on the login node just now.')
    expect(checkedWords(1000, 1000 + 5 * 60)).toBe('Checked on the login node 5 min ago.')
  })
})

// 2026-12-08: the owner wanted to see in Tools whether Globus is set up for each cluster
describe('the Globus row', () => {
  const cluster = (over = {}) => ({ id: 'sdsc', name: 'SDSC Expanse', collection_id: 'c1', collection_name: 'Expanse Lustre', ...over })
  const status = (over = {}) => ({ client_id: 'id', signed_in: true, clusters: [cluster()], wants: [], ...over })
  const text = (l: { text: string; strong?: string; after?: string }) => `${l.text}${l.strong ?? ''}${l.after ?? ''}`

  it('ready: names the collection, and opens Transfer', () => {
    const r = globusLine(status(), 'sdsc')
    expect(r.step).toBe('open')
    expect(r.line.dot).toBe('ok')
    expect(r.line.strong).toBe('Expanse Lustre')
    expect(text(r.line)).toBe('Uses Expanse Lustre')
  })
  it('a collection that wants an account from a domain says which', () => {
    const want = { cluster: 'sdsc', name: 'SDSC Expanse', collection: 'Expanse Lustre', kind: 'domain', domains: ['access-ci.org'], message: '' }
    const r = globusLine(status({ wants: [want] }), 'sdsc')
    expect(r.step).toBe('signin')
    expect(r.line.dot).toBe('warn')
    expect(text(r.line)).toBe('Sign in to Expanse Lustre with your access-ci.org account')
  })
  it('a collection that wants an Allow says so', () => {
    const want = { cluster: 'sdsc', name: 'SDSC Expanse', collection: 'Expanse Lustre', kind: 'consent', domains: [], message: '' }
    expect(text(globusLine(status({ wants: [want] }), 'sdsc').line)).toBe('Allow HPC Hub to use Expanse Lustre')
  })
  it('another cluster asking for a sign-in leaves this one ready', () => {
    const want = { cluster: 'delta', name: 'NCSA Delta', collection: 'x', kind: 'consent', domains: [], message: '' }
    expect(globusLine(status({ wants: [want] }), 'sdsc').step).toBe('open')
  })
  it('no collection yet: pick one', () => {
    const r = globusLine(status({ clusters: [cluster({ collection_id: '', collection_name: '' })] }), 'sdsc')
    expect(r.step).toBe('pick')
    expect(r.line.dot).toBe('warn')
  })
  it('a cluster Globus does not list yet: pick one', () => {
    expect(globusLine(status({ clusters: [] }), 'sdsc').step).toBe('pick')
  })
  it('not signed in to Globus, or no Client ID: set up', () => {
    expect(globusLine(status({ signed_in: false }), 'sdsc').step).toBe('setup')
    expect(globusLine(status({ client_id: '' }), 'sdsc').step).toBe('setup')
    expect(globusLine(status({ signed_in: false }), 'sdsc').line.dot).toBe('off')
  })
  it('has no dashes', () => {
    for (const s of [status(), status({ signed_in: false }), status({ clusters: [] })]) {
      expect(text(globusLine(s, 'sdsc').line)).not.toMatch(/[—–]/)
    }
  })
})
