// A server's key the first time: what the window shows, and that only a new key can be trusted.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { en } from '../../../i18n'
import type { HostKey, Question } from '../../../types/clusters'
import { KEY_TEST } from '../loginCopy'
import { QuestionDialog } from '../QuestionDialog'
import add from './AddServerDialog.tsx?raw'
import put from './PutKey.tsx?raw'
import { forgetCommand, showCommand, TrustKey } from './TrustKey'

vi.hoisted(() => { (globalThis as { window?: unknown }).window ??= globalThis })  // platform.ts looks at window
vi.mock('react-dom', async (real) => ({ ...await real<object>(), createPortal: (x: unknown) => x }))
vi.mock('../../ui/OnTop', () => ({ OnTop: ({ children }: { children: unknown }) => children }))
vi.mock('../../../rpc', () => ({ call: () => Promise.reject(new Error('not in tests')), rpc: {} }))
vi.mock('../../app/clipboard', () => ({ copyText: () => Promise.resolve() }))

const T = en.clusters.addServer.trust
const KEY: HostKey = { state: 'new', host: 'lab.example.edu', port: 2222, kind: 'ED25519', fingerprint: 'SHA256:now',
  trusted: [], text: '', entry: '[lab.example.edu]:2222' }
const nothing = () => {}
const html = (found: HostKey, error = '') =>
  renderToStaticMarkup(<TrustKey name="Lab server" found={found} error={error} onTrust={nothing} onCancel={nothing} />)

describe("a server's key", () => {
  it('new: shows the server, its key and how to check it, with Cancel and Trust', () => {
    const out = html(KEY)
    for (const text of ['Lab server', 'lab.example.edu', '2222', 'ED25519', 'SHA256:now', T.yes, en.common.cancel,
      showCommand('ED25519')]) expect(out).toContain(text)
  })
  it('says why it could not be saved', () => expect(html(KEY, 'a word')).toContain('a word'))
  it.each(['changed', 'revoked'] as const)('%s: both keys, and no button that trusts it', (state) => {
    const out = html({ ...KEY, state, text: 'why', trusted: [{ kind: 'RSA', fingerprint: 'SHA256:before' }] })
    for (const text of ['why', 'SHA256:before', 'SHA256:now']) expect(out).toContain(text)
    expect(out).not.toContain(T.yes)
    expect(out.includes('ssh-keygen -R')).toBe(state === 'changed')
  })
  it('the question of a sign-in shows the same window', () => {
    const q: Question = { id: '1', kind: 'confirm', cluster: 'lab', name: 'Lab server', host_key: KEY, prompt: 'words' }
    expect(renderToStaticMarkup(<QuestionDialog q={q} onAnswer={nothing} />)).toContain('SHA256:now')
  })
  it('the commands fit the key and the port', () => {
    expect(showCommand('ECDSA')).toBe('ssh-keygen -lf /etc/ssh/ssh_host_ecdsa_key.pub')
    expect(showCommand('RSA')).toContain('ssh_host_rsa_key.pub')
    expect(forgetCommand('lab.example.edu')).toBe('ssh-keygen -R lab.example.edu')
    expect(forgetCommand('[lab.example.edu]:2222')).toBe("ssh-keygen -R '[lab.example.edu]:2222'")
  })
  it('comes before the sign-in and before the Terminal tab where a password is typed', () => {
    expect(add.indexOf('trusted(target)')).toBeGreaterThan(0)
    expect(add.indexOf('trusted(target)')).toBeLessThan(add.indexOf("'servers.check'"))
    expect(put.indexOf('trusted(target)')).toBeGreaterThan(0)
    expect(put.indexOf('trusted(target)')).toBeLessThan(put.indexOf("'servers.copy_key_terminal'"))
  })
  it('the key test has words for a key that is not known', () => expect(KEY_TEST.new_key).toBe('clusters.login.test.newKey'))
})
