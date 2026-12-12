import { describe, expect, it } from 'vitest'

import dialog from './DuoDialog.tsx?raw'
import { DUO_OPTIONS, duoMethod, duoSteps, duoWaiting, resendButton, resentNote } from './duo'
import questions from '../Questions.tsx?raw'
import phone from '../../../../mobile/src/parts/Questions.tsx?raw'

// 2026-11-19: users without Duo Push (text messages, phone calls, passcodes) could not sign in
describe('the Duo method', () => {
  it('reads what is saved, old answers too', () => {
    expect(duoMethod(undefined)).toBe('push')
    expect(duoMethod('')).toBe('push')
    expect(duoMethod('push2')).toBe('push')
    expect(duoMethod('Phone')).toBe('phone')
    expect(duoMethod('sms')).toBe('sms')
    expect(duoMethod('passcode')).toBe('passcode')
    expect(duoMethod('123456')).toBe('passcode')
    expect(duoMethod('something odd')).toBe('push')
  })
  it('offers the four ways, push first', () => {
    expect(DUO_OPTIONS.map((o) => o.value)).toEqual(['push', 'phone', 'sms', 'passcode'])
  })
  it('the waiting window matches the way: a call says call, a push says push', () => {
    expect(duoWaiting('phone').title).toContain('call')
    expect(duoWaiting('push').text).toContain('Approve')
  })
})

// 2026-12-08: the waiting window didn't say whether the Duo was for the VPN or for SSH; the owner picked the
// checklist (design D): the VPN, SSH, then the compute node, with the step Duo waits for marked
const wulver = { name: 'Wulver (NJIT)', short: 'Wulver', org: 'NJIT', vpn: { enabled: true },
  request_node_on_connect: true }
const shape = (rows: ReturnType<typeof duoSteps>) => rows.map((r) => `${r.key}:${r.status}`)

describe('the sign-in checklist while Duo waits', () => {
  it('the VPN push: VPN now, then SSH and the node next', () => {
    const rows = duoSteps(wulver, 'push', 'vpn')
    expect(shape(rows)).toEqual(['vpn:now', 'ssh:next', 'node:next'])
    expect(rows[0].sub).toBe('NJIT network')
    expect(rows[0].side).toBe('Approve the Duo push')
    expect(rows[1].side).toBe('Next')
  })
  it('the SSH push: the VPN is done, SSH now', () => {
    const rows = duoSteps(wulver, 'push', 'ssh')
    expect(shape(rows)).toEqual(['vpn:done', 'ssh:now', 'node:next'])
    expect(rows[0].side).toBe('Connected')
    expect(rows[1].sub).toBe('Wulver login')
    expect(rows[1].side).toBe('Approve the Duo push')
  })
  it('a phone call says call', () => {
    expect(duoSteps(wulver, 'phone', 'ssh')[1].side).toBe('Answer the Duo call')
  })
  it('no VPN on the cluster: no VPN row; no node asked for: no node row', () => {
    const delta = { name: 'NCSA Delta', short: 'Delta', vpn: { enabled: false } }
    expect(shape(duoSteps(delta, 'push', 'ssh'))).toEqual(['ssh:now'])
    expect(shape(duoSteps({ ...wulver, request_node_on_connect: false }, 'push', 'ssh'))).toEqual(['vpn:done', 'ssh:now'])
  })
  it('without the organization the VPN row still says what it is', () => {
    expect(duoSteps({ name: 'Test', vpn: { enabled: true } }, 'push', 'vpn')[0].sub).toBe('University network')
  })
  it('an older backend that does not say: no checklist, the window as it was', () => {
    expect(duoSteps(wulver, 'push', undefined)).toEqual([])
    expect(duoSteps(wulver, 'push', '')).toEqual([])
    expect(duoSteps(wulver, 'push', 'other')).toEqual([])
  })
  it('has no dashes', () => {
    for (const step of ['vpn', 'ssh']) {
      for (const r of duoSteps(wulver, 'phone', step)) expect(`${r.title} ${r.sub} ${r.side}`).not.toMatch(/[—–]/)
    }
  })
})

// 2026-12-11, the owner: "add option to resend the duo, like after 5 seconds, show the button", then "5, 10, 15"
describe('Send a new push', () => {
  const at = 1_000_000
  const first = { count: 0, sending: false, in: 5 }
  const again = { count: 1, sending: false, in: 10 }
  it('comes 5 seconds after the push', () => {
    expect(resendButton(first, at + 5000, at, 'push')).toBeNull()
    expect(resendButton(first, at + 5000, at + 4900, 'push')).toBeNull()
    expect(resendButton(first, at + 5000, at + 5000, 'push')).toEqual({ label: 'Send a new push', off: false })
  })
  it('after a press it counts down, and can be pressed only at the end', () => {
    expect(resendButton(again, at + 10_000, at, 'push')).toEqual({ label: 'Send a new push (10 s)', off: true })
    expect(resendButton(again, at + 10_000, at + 9_200, 'push')).toEqual({ label: 'Send a new push (1 s)', off: true })
    expect(resendButton(again, at + 10_000, at + 10_000, 'push')).toEqual({ label: 'Send a new push', off: false })
  })
  it('while the new push is on its way it can not be pressed', () => {
    expect(resendButton({ count: 1, sending: true, in: 0 }, at, at, 'push')?.off).toBe(true)
  })
  it('a phone call is called again, not pushed', () => {
    expect(resendButton(first, at, at, 'phone')?.label).toBe('Call again')
    expect(resentNote(again, 'phone')).toContain('latest call')
  })
  it('no button where the backend can not send it again, or is an older one', () => {
    expect(resendButton(null, at, at, 'push')).toBeNull()
    expect(resendButton(undefined, at, at, 'push')).toBeNull()
  })
  it('says the newest push is the one to approve, once it is out', () => {
    expect(resentNote(first, 'push')).toBe('')
    expect(resentNote({ count: 1, sending: true, in: 0 }, 'push')).toBe('')
    expect(resentNote(again, 'push')).toContain('newest')
  })
  it('the computer and the phone both ask the backend, which keeps the wait', () => {
    for (const src of [questions, phone]) {
      expect(src).toContain("'clusters.resend_duo', { cluster: id }")
      expect(src).toContain('onResend={() => resendDuo(duo.id)}')
      expect(src).toContain('resend={duo.duo_resend}')
    }
  })
  it('the old button, which starts the whole sign-in again, stays only where this one can not be', () => {
    expect(dialog).toContain('{late && !resend && <EButton')
  })
})
