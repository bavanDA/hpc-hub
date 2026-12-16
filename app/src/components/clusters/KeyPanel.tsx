import { Check, Copy, ExternalLink, FolderOpen, Info, KeyRound, ShieldCheck } from 'lucide-react'
import { useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { BUSY } from '../../types/clusters'
import { EButton } from '../e/EButton'
import { Spinner } from '../ui/Spinner'
import { KeyStep } from './KeyStep'
import { KeyTestResult } from './KeyTestResult'
import { copy, keyLine as keyLineOf, keyTestText, who } from './loginCopy'
import { ownVpnLogin } from './settings/changes'
import { useClusters } from './store'
import { useCameUp, useKeyPageReach } from './keyPageReach'
import { useKeySignIn, type PanelProps } from './useKeySignIn'

export function KeyPanel(props: PanelProps) {
  const { cluster: c, user, onUser } = props
  const s = useKeySignIn(props)
  const [open, setOpen] = useState<number | null>(null)  // a done step you opened again
  const [known, setKnown] = useState(!!props.signedIn)  // connected with this username: no need to try it
  const works = !!s.test?.ok || (known && !s.test && !!s.key && s.added)
  const hasVpn = c.vpn.enabled
  const VPN = 0, KEY = hasVpn ? 1 : 0, ADD = hasVpn ? 2 : 1, TEST = hasVpn ? 3 : 2
  const org = who(c)
  const file = s.key?.file ?? ''
  const keyLine = keyLineOf(s.how, file)
  const toTest = () => { s.setAdded(true); setOpen(null) }
  // VPN / campus network comes first (step 1) for VPN clusters like Yale: check every second whether the cluster's
  // network answers (campus Wi-Fi, Yale's VPN app, or HPC Hub's VPN). Once up, step 1 finishes by itself and moves
  // to the SSH key steps; if the key is already there, the key page opens automatically when the network comes up.
  const session = useClusters().sessions[c.id]
  const vpnUp = session?.state === 'Connected'
  const vpnBusy = !!session && BUSY.includes(session.state)
  const [vpnError, setVpnError] = useState('')
  const watching = hasVpn && !!c.key_page && !vpnUp && !works
  const reach = useKeyPageReach(c.id, watching)
  const reachOk = reach?.reachable ?? null
  const onNet = !hasVpn || vpnUp || reachOk === true
  const needVpn = hasVpn && !onNet
  const checkingNet = needVpn && watching && reachOk === null && !vpnBusy && !vpnError && session?.state !== 'Error'
  const reached = needVpn ? VPN : !s.key ? KEY : !s.added ? ADD : works ? TEST + 1 : TEST
  const at = open ?? reached
  const state = (n: number) => (n === at ? 'open' : n < reached ? 'done' : 'later')
  // seen only while watching (or the VPN is up): already being on campus doesn't auto-open the key page unexpectedly
  const seen = !hasVpn ? null : vpnUp ? true : watching ? reachOk : null
  useCameUp(seen, () => { if (s.key && !s.added) s.openPage() })
  // a VPN that signs in with the username needs it first; one with a login of its own (Yale's Microsoft page) asks
  // for that on its page, so nothing is asked here (2026-11-22, owner: "why do you ask for username when you
  // don't need that")
  const askUser = !ownVpnLogin(c.vpn) && !known
  const ready = !askUser || !!user.trim()
  // Key setup brings up HPC Hub's own VPN (setup: true) so it needs no admin and never leaves the cluster card in
  // VPN only; a failure is said, never swallowed (2026-11-22: "connect Yale VPN doesn't work" showed nothing)
  const connectVpn = () => {
    setVpnError('')
    call('clusters.connect', { cluster: c.id, setup: true, username: user.trim() })
      .catch((e: Error) => setVpnError(e.message))
  }
  const vpnDoneText = (vpnUp || reach?.viaVpn)
    ? t('clusters.login.vpnUp', { who: org })
    : t('clusters.login.vpnNotNeeded', { who: org })

  return (
    <div className="flex flex-col">
      {hasVpn && (
        <KeyStep n={1} state={state(VPN)}
          title={state(VPN) === 'done' ? t('clusters.login.stepVpnDone', { who: org }) : t('clusters.login.stepVpn', { who: org })}
          done={vpnDoneText}>
          {checkingNet ? (
            <p className="flex items-center gap-2 text-sm text-dim"><Spinner />{t('clusters.login.vpnChecking', { who: org })}</p>
          ) : (
            <>
              <p>{t('clusters.login.vpnFirst', { who: org })}</p>
              {askUser && (
                <div className="flex flex-col gap-1.5">
                  <label htmlFor="vpn-user" className="text-sm text-dim">
                    {c.username_label || t('clusters.keyPanel.username')}</label>
                  <input id="vpn-user" value={user} spellCheck={false} autoComplete="username"
                    placeholder={copy.usernameHint}
                    onChange={(e) => { onUser(e.target.value); setVpnError('') }}
                    onKeyDown={(e) => { if (e.key === 'Enter' && ready && !vpnBusy) { e.preventDefault(); connectVpn() } }}
                    className="h-10 rounded-lg border border-line-strong bg-window px-3 outline-none
                      placeholder:text-faint focus:border-accent focus:ring-1 focus:ring-accent" />
                </div>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <EButton icon={vpnBusy ? undefined : ShieldCheck} onClick={connectVpn}
                  disabled={vpnBusy || !ready}>
                  {vpnBusy && <Spinner />}{copy.connectVpn(c)}</EButton>
              </div>
              {!vpnBusy && <p className="text-sm text-dim">{t('clusters.login.vpnWatch', { who: org })}</p>}
              {vpnBusy && session?.detail && <p className="text-sm text-dim">{session.detail}</p>}
              {session?.state === 'Error' && session.detail && <p className="text-sm text-bad">{session.detail}</p>}
              {vpnError && <p className="text-sm text-bad">{vpnError}</p>}
            </>
          )}
        </KeyStep>
      )}
      <KeyStep n={KEY + 1} state={state(KEY)} title={state(KEY) === 'done' ? t('clusters.login.stepKeyDone') : t('clusters.login.stepKey')} done={keyLine}
        change={t('clusters.login.change')} onOpen={() => setOpen(KEY)}>
        {s.key === undefined ? <Spinner /> : (
          <>
            {s.key && <p className="text-sm text-dim">{keyLine}</p>}
            <div className="flex flex-wrap items-center gap-2">
              {!s.key && <EButton icon={s.busy ? undefined : KeyRound} onClick={s.make}
                disabled={s.busy}>{s.busy && <Spinner />}{t('clusters.login.createKey')}</EButton>}
              <EButton icon={FolderOpen} onClick={() => { s.pick(); setOpen(null) }}>{t('clusters.login.useMine')}</EButton>
            </div>
          </>
        )}
      </KeyStep>
      <KeyStep n={ADD + 1} state={state(ADD)} title={t('clusters.login.stepAdd', { who: org })} done={t('clusters.login.pasted')} change={t('clusters.login.change')}
        onOpen={() => setOpen(ADD)}>
        {s.key && <>
          <div className="flex h-10 items-center gap-2 rounded-lg border border-line-strong pr-1 pl-3">
            <code className="min-w-0 flex-1 truncate font-mono text-xs text-dim" title={s.key.public}>
              {s.key.public}</code>
            <EButton kind="quiet" icon={s.copied ? Check : Copy} onClick={s.copyKey} className="h-8 px-2.5 text-sm">
              {s.copied ? t('clusters.login.copied') : t('clusters.login.copyKey')}</EButton>
          </div>
          <p>{t('clusters.login.pasteIt', { who: org })}</p>
          <div className="flex flex-wrap items-center gap-2">
            <EButton onClick={s.openPage}>{t('clusters.login.openPage')}<ExternalLink size={16} /></EButton>
            <EButton onClick={toTest}>{t('clusters.login.pastedIt')}</EButton>
            <EButton kind="quiet" onClick={toTest}>{t('clusters.login.alreadyAdded')}</EButton>
          </div>
          {c.key_page_note && <p className="flex gap-2 text-sm text-dim">
            <Info size={14} className="mt-[3px] shrink-0" />{c.key_page_note}</p>}
        </>}
      </KeyStep>
      <KeyStep n={TEST + 1} state={state(TEST)} title={t('clusters.login.stepTest')} done={t('clusters.login.signedInAs', { user: user.trim() })}
        change={t('clusters.login.change')} onOpen={() => setOpen(TEST)} last>
        <div className="flex flex-col gap-1.5">
          <label htmlFor="key-user" className="text-sm text-dim">
            {c.username_label || t('clusters.keyPanel.username')}</label>
          <div className="flex gap-2">
            <input id="key-user" value={user} placeholder={copy.usernameHint} spellCheck={false}
              autoComplete="username" autoFocus
              onChange={(e) => { onUser(e.target.value); setKnown(false); s.clearTest() }}
              onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); if (user.trim()) s.check() } }}
              className="h-10 min-w-0 flex-1 rounded-lg border border-line-strong bg-window px-3 outline-none
                placeholder:text-faint focus:border-accent focus:ring-1 focus:ring-accent" />
            <EButton onClick={s.check} disabled={!user.trim() || s.busy}>
              {s.busy && <Spinner />}{s.test && !works ? t('clusters.login.tryAgain') : t('clusters.login.try')}</EButton>
          </div>
        </div>
        {s.busy && c.second_factor !== 'code' && <p className="text-sm text-dim">{t('clusters.login.duoNow')}</p>}
        {s.test && !works && <KeyTestResult test={s.test} text={keyTestText(s.test, org)} />}
        {s.test?.reason === 'no_vpn' && c.vpn.enabled && (
          <div className="flex flex-col gap-1.5"><div><EButton onClick={connectVpn}>{copy.connectVpn(c)}</EButton></div>
            {vpnError && <p className="text-sm text-bad">{vpnError}</p>}</div>
        )}
      </KeyStep>
      {s.error && <p className="pb-2 text-sm text-bad">{s.error}</p>}
    </div>
  )
}
