import { afterEach, describe, expect, it } from 'vitest'

import { en, fromWire, setLanguage, t } from '../i18n'
import phoneCard from '../../../mobile/src/parts/ClusterCard.tsx?raw'
import card from './ClusterCard.tsx?raw'
import { dropped, lostWhy, reconnectStep } from './clusters/dropped'
import panel from './clusters/NotConnected.tsx?raw'

// A connection lost after the laptop slept is not a failed sign-in: the card says Dropped (or that it is waiting
// for the network to connect again by itself), offers Reconnect, and has no Report link.
afterEach(() => setLanguage('en', en))

describe('a dropped connection', () => {
  it('is told apart from a failed sign-in', () => {
    expect(dropped({ id: 'wulver', state: 'Error', detail: 'Connection lost' })).toBe(true)
    expect(dropped({ id: 'wulver', state: 'Error', detail: 'Permission denied (publickey)' })).toBe(false)
    expect(dropped({ id: 'wulver', state: 'Connected', detail: 'Connection lost' })).toBe(false)
    expect(dropped(undefined)).toBe(false)
  })

  it('is told apart in another language too: the detail arrives translated (rpc.ts), not in English', () => {
    setLanguage('de', { backend: { connect: { lost: 'Verbindung verloren' } } })
    const detail = fromWire({ $t: 'backend.connect.lost', en: 'Connection lost' })
    expect(detail).toBe('Verbindung verloren')
    expect(dropped({ id: 'wulver', state: 'Error', detail })).toBe(true)
    expect(dropped({ id: 'wulver', state: 'Error', detail: 'Connection lost' })).toBe(false)  // English in German: not it
  })

  it('says it connects again by itself while it waits, and offers Reconnect', () => {
    expect(card).toContain("[t('clusters.card.status.waitingNetwork'), 'busy']")
    expect(t('clusters.card.status.waitingNetwork')).toBe('Waiting for the network')
    expect(card).toContain("s.reconnecting ? 'clusters.card.droppedReconnecting'")
    expect(t('clusters.card.droppedReconnecting', { detail: 'Connection lost' }))
      .toContain('picks it up again if your sign-in is still open, with no Duo')
    expect(card).toContain("dropped(s) ? t('clusters.card.reconnect')")
    expect(card).toContain('!dropped(s) && <ReportLink')
    expect(panel).toContain('session?.reconnecting')
    expect(panel).toContain('isDropped(session)')
  })

  // A Windows tester, 2026-12-07, after hibernating: "Out of the blue, it asked for Duo push. It shouldn't ask for
  // Duo push unless I ask for it!" HPC Hub no longer signs in again by itself; the card says what Reconnect asks.
  it('says Reconnect sends the Duo push, so it comes only when you ask', () => {
    expect(reconnectStep({ second_factor: 'duo' })).toBe('sends a Duo push to your phone')
    expect(reconnectStep({})).toBe('sends a Duo push to your phone')  // Duo is the default
    expect(t('clusters.card.droppedDetail', { detail: 'Connection lost', step: reconnectStep({}) }))
      .toBe('Connection lost. Reconnect sends a Duo push to your phone.')
    expect(card).toContain("{ detail: s.detail ?? '', step: reconnectStep(c) }")
    expect(t('clusters.notConnected.droppedReconnect', { name: 'Wulver', step: reconnectStep({}) }))
      .toBe('Lost connection to Wulver. Reconnect sends a Duo push to your phone.')
    expect(panel).toContain("t('clusters.notConnected.lost', { step: reconnectStep(cluster) })")
    expect(t('clusters.notConnected.lost', { step: reconnectStep({}) })).toContain("doesn't sign in again by itself")
  })

  it('a code cluster says Reconnect asks for the code', () => {
    expect(reconnectStep({ second_factor: 'code' })).toBe('asks for your authenticator code')
    expect(t('clusters.card.droppedDetail', { detail: 'Connection lost', step: reconnectStep({ second_factor: 'code' }) }))
      .toBe('Connection lost. Reconnect asks for your authenticator code.')
  })

  it('never promises to sign in again by itself while it waits', () => {
    for (const key of ['clusters.card.droppedReconnecting', 'clusters.notConnected.droppedReconnecting',
      'clusters.notConnected.lostReconnecting'] as const) {
      expect(t(key, { detail: 'Connection lost', name: 'Wulver' })).toMatch(/if your sign-in is still open/)
    }
  })

  // Two reports said only "Connection lost": the reason stopped at the log.
  it('gives the reason the backend found, and only while the connection is lost', () => {
    const why = 'The VPN went down.'
    expect(lostWhy({ id: 'wulver', state: 'Error', detail: 'Connection lost', lost_why: why })).toBe(why)
    expect(lostWhy({ id: 'wulver', state: 'Error', detail: 'Connection lost' })).toBe('')  // an older backend, or unknown
    expect(lostWhy({ id: 'wulver', state: 'Error', detail: 'Permission denied (publickey)', lost_why: why })).toBe('')
    expect(lostWhy({ id: 'wulver', state: 'Connected', detail: '', lost_why: why })).toBe('')
    for (const source of [card, phoneCard]) expect(source).toMatch(/\{why && <p [^>]*>\{why\}<\/p>\}/)
  })

  it('sends the reason with a report from the phone card, which has a Report link there', () => {
    expect(phoneCard).toContain("error={[`${c.name}: ${s.detail}`, why].filter(Boolean).join('. ')}")
  })

  it('says what to do about a VPN that carries nothing', () => {
    expect(t('backend.connect.lostWhy.vpnSilent')).toBe('The VPN is on, but nothing gets through it. Connect again to '
      + 'restart the VPN. Still no answer? The cluster may be down.')
  })
})
