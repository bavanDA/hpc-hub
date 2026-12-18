// The community sign-in rows, drawn as HTML for each status (no page here), and the Report window sending the
// box's answer with the report.
import type { ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { en } from '../../i18n'
import dialog from '../report/ReportDialog.tsx?raw'
import signIn from './CommunitySignIn.tsx?raw'
import rows from './CommunityRows.tsx?raw'
import { ReportCommunityLine, SettingsCommunityLine } from './CommunityRows'

vi.mock('../../rpc', () => ({ call: vi.fn() }))
vi.mock('../app/openLink', () => ({ openLink: vi.fn() }))
vi.mock('../useToast', () => ({ useToast: () => vi.fn() }))

const c = en.app.community
const out = { signed_in: false }
const waiting = { signed_in: true, masked: 'j***@example.edu', state: 'verified', name: null, credit: null }
const counting = { signed_in: true, masked: 'j***@example.edu', state: 'approved', name: 'jdoe', credit: true }
const noop = () => {}
const html = (node: ReactElement) => renderToStaticMarkup(node).replaceAll('&#x27;', "'")

describe('the Report window', () => {
  it('offers Sign in and says the report goes without a name when signed out', () => {
    const got = html(<ReportCommunityLine status={out} count={true} onCount={noop} noted onSignIn={noop} />)
    expect(got).toContain(c.reportNotSignedIn)
    expect(got).toContain(c.signIn)
    expect(got).not.toContain('role="checkbox"')
  })
  it('starts every report without your name, also right after signing in from it (2026-12-18)', () => {
    expect(dialog).toContain('const [count, setCount] = useState(false)')
    expect(rows).not.toContain('onCount(true)')
    expect(c.reportBox).toBe('Put my name on this report ({who})')
  })
  it('has a box with who you are and, on the waitlist, that points come only after approval', () => {
    const got = html(<ReportCommunityLine status={waiting} count={true} onCount={noop} noted onSignIn={noop} />)
    expect(got).toContain(c.reportBox.replace('{who}', 'j***@example.edu'))
    expect(got).toContain('aria-checked="true"')
    expect(got).toContain(c.waiting)
  })
  it('can be unticked, and the window sends that answer with the report', () => {
    const got = html(<ReportCommunityLine status={counting} count={false} onCount={noop} noted onSignIn={noop} />)
    expect(got).toContain('aria-checked="false"')
    expect(got).toContain(c.counting.replace('{name}', 'jdoe'))
    expect(dialog).toContain("screenshot: withShot ? shot : '', count })")
    expect(dialog).toContain('<ReportCommunityRow count={count} onCount={setCount} noted={!!note.trim()} />')
  })
})

describe('a report without a note', () => {
  it('says plainly it earns no points, and only then', () => {
    const bare = html(<ReportCommunityLine status={counting} count onCount={noop} noted={false} onSignIn={noop} />)
    expect(bare).toContain(c.noNote)
    const noted = html(<ReportCommunityLine status={counting} count onCount={noop} noted onSignIn={noop} />)
    expect(noted).not.toContain(c.noNote)
  })
})

describe('Settings', () => {
  const props = { busy: false, onSignIn: noop, onSignOut: noop, onOpenPage: noop }
  it('signed out: Sign in', () => {
    const got = html(<SettingsCommunityLine {...props} status={out} />)
    expect(got).toContain(c.notSignedIn)
    expect(got).toContain(c.signIn)
    expect(got).not.toContain(c.signOut)
  })
  it('signed in: who, what reports earn, Open your page and Sign out', () => {
    const got = html(<SettingsCommunityLine {...props} status={counting} />)
    expect(got).toContain(c.signedInAs.replace('{who}', 'jdoe'))
    for (const want of [c.counting.replace('{name}', 'jdoe'), c.openPage, c.signOut]) expect(got).toContain(want)
  })
})

describe('signing in', () => {
  it('asks for the email, then the code, and says a new account waits for approval', () => {
    for (const want of ["'community.join'", "'community.verify'", "'community.resend'", "t('app.community.waitlistNote')"]) {
      expect(signIn).toContain(want)
    }
    expect(signIn.replace(/^\s*\/\/.*$/gm, '')).not.toMatch(/token/i)  // the token stays in the backend
  })
})
