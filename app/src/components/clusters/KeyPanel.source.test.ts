// Setup's Connect VPN for a key page (Yale): 2026-11-22, "connect Yale VPN doesn't work". It needed a VPN login
// setup never asked for, and the button swallowed the error.
import { describe, expect, it } from 'vitest'

import panel from './KeyPanel.tsx?raw'
import signIn from './useKeySignIn.ts?raw'

describe('Connect VPN in setup', () => {
  it('asks only for a username the VPN signs in with; a VPN with its own login asks on its page', () => {
    expect(panel).toContain('const askUser = !ownVpnLogin(c.vpn) && !known')
    expect(panel).not.toContain('vpn_username')
    expect(panel).toContain("call('clusters.connect', { cluster: c.id, setup: true, username: user.trim() })")
    expect(panel).toContain('disabled={vpnBusy || !ready}')
  })
  it('says why it failed, never nothing', () => {
    expect(panel).not.toMatch(/\.catch\(\(\) => setWantPage\(false\)\)/)
    expect(panel).not.toMatch(/vpn_only: true \}\)\s*\.catch\(\(\) => \{\}\)/)
    expect(panel).toContain('.catch((e: Error) => setVpnError(e.message))')
    expect(panel.match(/\{vpnError && <p className="text-sm text-bad">\{vpnError\}<\/p>\}/g)).toHaveLength(2)
  })
  it('opens the key page automatically once the network comes up and a key is ready', () => {
    expect(panel).toContain('useCameUp(seen, () => { if (s.key && !s.added) s.openPage() })')
    expect(panel).toContain('const seen = !hasVpn ? null : vpnUp ? true : watching ? reachOk : null')
  })
  it('puts VPN / campus check first (step 1), then SSH key steps', () => {
    expect(panel).toContain('const VPN = 0, KEY = hasVpn ? 1 : 0, ADD = hasVpn ? 2 : 1, TEST = hasVpn ? 3 : 2')
    expect(panel).toContain('const reached = needVpn ? VPN : !s.key ? KEY : !s.added ? ADD : works ? TEST + 1 : TEST')
    expect(panel).toContain("t('clusters.login.vpnNotNeeded', { who: org })")
    expect(panel).not.toContain('ON_CAMPUS')
    expect(panel).not.toContain('setCampus')
    expect(panel).toContain('const watching = hasVpn && !!c.key_page && !vpnUp && !works')
    expect(panel).toContain('const reach = useKeyPageReach(c.id, watching)')
    expect(panel).toContain('const needVpn = hasVpn && !onNet')
    expect(panel.indexOf('state(VPN)')).toBeLessThan(panel.indexOf('state(KEY)'))
  })
  // 2026-12-16: Connect right after adding the key said "Permission denied (publickey...)": Yale takes up to 10 minutes
  it('tells the backend when you say the key is on the key page, so a refused Connect says to wait', () => {
    expect(panel).toContain('const toTest = () => { s.saidAdded(); setOpen(null) }')
    expect(panel).not.toContain('s.setAdded(true)')
    expect(signIn).toContain("call('keys.added', { cluster: c.id })")
  })
})
