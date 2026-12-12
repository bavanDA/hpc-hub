// How you answer Duo on a cluster (Settings): the same four ways as hpc_hub/connect/prompts.py's duo_action.
import { t } from '../../i18n'
import type { DuoResend } from '../../types/clusters'

export type DuoMethod = 'push' | 'phone' | 'sms' | 'passcode'

// label is read when shown, so it is the text of the language in use then
const option = (value: DuoMethod) => ({ value, get label() { return t(`clusters.duo.${value}`) } })
export const DUO_OPTIONS: { value: DuoMethod; readonly label: string }[] =
  (['push', 'phone', 'sms', 'passcode'] as const).map(option)

/** The saved answer as one of the four ("push2" is a second phone's push; an old saved number is a passcode). */
export function duoMethod(answer: string | undefined): DuoMethod {
  const a = (answer ?? '').trim().toLowerCase()
  for (const m of ['push', 'phone', 'sms', 'passcode'] as const) if (a.startsWith(m)) return m
  return /^\d+$/.test(a) ? 'passcode' : 'push'
}

/** What the waiting window says while Duo is on its way (text messages and passcodes ask for a code instead). */
export function duoWaiting(method: DuoMethod): { title: string; text: string } {
  return method === 'phone'
    ? { title: t('clusters.duo.callTitle'), text: t('clusters.duo.callText') }
    : { title: t('clusters.duo.pushTitle'), text: t('clusters.duo.pushText') }
}

export type DuoStep = { key: 'vpn' | 'ssh' | 'node'; title: string; sub: string; status: 'done' | 'now' | 'next'
  side: string }

/** The sign-in as a checklist while Duo waits (2026-12-08, the owner picked design D of
 * hpc-hub-review/mockups/duo-dialog-designs.html): the VPN (when the cluster uses one), SSH, then the compute node
 * (when one is asked for on connect), with the step Duo waits for marked. step is the session's duo_for; [] when
 * the backend didn't say (an older one): then the window looks as it did. */
export function duoSteps(cluster: { name: string; org?: string; short?: string; vpn?: { enabled: boolean }
  request_node_on_connect?: boolean }, method: DuoMethod, step: string | undefined): DuoStep[] {
  if (step !== 'vpn' && step !== 'ssh') return []
  const act = t(method === 'phone' ? 'clusters.duo.answerIt' : 'clusters.duo.approveIt')
  const rows: DuoStep[] = []
  if (cluster.vpn?.enabled || step === 'vpn') {
    rows.push({ key: 'vpn', title: t('clusters.duo.stepVpn'),
      sub: cluster.org ? t('clusters.duo.stepVpnSub', { org: cluster.org }) : t('clusters.duo.stepVpnSubPlain'),
      status: step === 'vpn' ? 'now' : 'done', side: step === 'vpn' ? act : t('clusters.duo.stepDone') })
  }
  rows.push({ key: 'ssh', title: t('clusters.duo.stepSsh'),
    sub: t('clusters.duo.stepSshSub', { name: cluster.short || cluster.name }),
    status: step === 'ssh' ? 'now' : 'next', side: step === 'ssh' ? act : t('clusters.duo.stepNext') })
  if (cluster.request_node_on_connect) {
    rows.push({ key: 'node', title: t('clusters.duo.stepNode'), sub: t('clusters.duo.stepNodeSub'), status: 'next',
      side: '' })
  }
  return rows
}

/** The button that sends the push again (2026-12-11): it comes 5 seconds after the push, and after each press it counts
 * down before it can be pressed again (5, 10, 15... seconds; the backend keeps the same wait, connect/duo_resend.py).
 * readyAt: when that wait is over, on this computer's clock. null: no button. */
export function resendButton(resend: DuoResend | null | undefined, readyAt: number, now: number, method: DuoMethod):
  { label: string; off: boolean } | null {
  if (!resend) return null
  if (resend.sending) return { label: t('clusters.duo.sendingNew'), off: true }
  const label = t(method === 'phone' ? 'clusters.duo.callAgain' : 'clusters.login.newPush')
  const seconds = Math.ceil((readyAt - now) / 1000)
  if (seconds <= 0) return { label, off: false }
  return resend.count ? { label: t('clusters.duo.sendIn', { label, seconds }), off: true } : null
}

/** What the window says after a push was sent again: the ones before it no longer count. */
export const resentNote = (resend: DuoResend | null | undefined, method: DuoMethod) =>
  resend?.count && !resend.sending ? t(method === 'phone' ? 'clusters.duo.newestCall' : 'clusters.duo.newest') : ''
