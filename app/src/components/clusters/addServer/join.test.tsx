// Join a server, for the person who doesn't run it: their public key with Copy, or Make a new key without one, and
// Add a server opens with that key picked.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { en } from '../../../i18n'
import type { MyKey, ServerKeys } from '../../../types/clusters'
import page from '../../../pages/Clusters.tsx?raw'
import join from './JoinDialog.tsx?raw'
import { JoinKey } from './JoinDialog'

vi.hoisted(() => { (globalThis as { window?: unknown }).window ??= globalThis })  // platform.ts looks at window
vi.mock('../../../rpc', () => ({ call: () => Promise.reject(new Error('not in tests')) }))
vi.mock('../../app/clipboard', () => ({ copyText: () => Promise.resolve() }))

const J = en.clusters.join
const KEY: MyKey = { path: '/home/jdoe/.ssh/id_ed25519', file: 'id_ed25519', kind: 'ed25519', made: 0, made_on: '',
  public: 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleOnly jdoe@laptop' }
const keys = (k: MyKey | null, there = false): ServerKeys =>
  ({ default: k, keys: [], new_name: 'hpchub_ed25519', new_exists: there })
const html = (k: ServerKeys, made: MyKey | null = null) =>
  renderToStaticMarkup(<JoinKey keys={k} made={made} busy={false} onMake={() => {}} />)

describe('Join a server', () => {
  it('shows your public key with Copy', () => {
    const out = html(keys(KEY))
    expect(out).toContain(KEY.public)
    expect(out).toContain('~/.ssh/id_ed25519.pub')
    expect(out).toContain(en.common.copy)
    expect(out).not.toContain(J.make)
  })
  it('without a key: Make a new key, and no Copy', () => {
    const out = html(keys(null))
    expect(out).toContain(J.none)
    expect(out).toContain(J.make)
    expect(out).toContain(J.noneText.replace('{file}', '~/.ssh/hpchub_ed25519'))
    expect(out).not.toContain(en.common.copy)
    expect(html(keys(null, true))).toContain(J.use)  // HPC Hub's key is there already: Use it
  })
  it('shows and copies only one public key line: anything else is no key', () => {
    for (const odd of ['ssh-ed25519 AAAAC3 jdoe@laptop\nssh-rsa AAAAB3 jdoe@laptop', 'notes about my keys',
      '-----BEGIN OPENSSH PRIVATE KEY-----\nb3Blbn\n-----END OPENSSH PRIVATE KEY-----']) {
      const out = html(keys({ ...KEY, public: odd }))
      expect(out).toContain(J.none)
      expect(out).not.toContain(en.common.copy)
      expect(out).not.toContain(odd.split('\n')[0])
    }
    expect(html(keys(null), { ...KEY, public: 'ssh-ed25519 AAAA$(id)' })).toContain(J.none)
  })
  it('the key made here is shown at once', () => {
    const made = { ...KEY, path: '/home/jdoe/.ssh/hpchub_ed25519', public: 'ssh-ed25519 AAAAMadeHere jdoe@laptop' }
    expect(html(keys(null), made)).toContain('ssh-ed25519 AAAAMadeHere jdoe@laptop')
  })
  it('makes the key with servers.make_key, and Add a server opens with it picked', () => {
    expect(join).toContain("call<MyKey>('servers.make_key')")
    expect(join).toContain("setDraft(made ? { open: true, choice: 'new', made } : { open: true })")
  })
  it('sits next to Add a server on the Clusters page', () => {
    expect(page).toContain("<EButton icon={Plus} onClick={openDraft}>{t('clusters.addServer.open')}</EButton>\n"
      + "        <EButton icon={KeyRound} onClick={() => setJoining(true)}>{t('clusters.join.open')}</EButton>")
  })
})
