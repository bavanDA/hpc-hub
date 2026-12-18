// The community site's sign-in where it is used: a row in the Report window (add this report to your account, or
// sign in) and a row in Settings > Help (who you are there, open your page, sign out). Both read
// community.status when shown; signing in opens CommunitySignIn over them.
import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { openLink } from '../app/openLink'
import { CheckRow } from '../e/CheckRow'
import { EButton } from '../e/EButton'
import { Row } from '../e/Row'
import { noted } from '../report/recent'
import { useToast } from '../useToast'
import { SIGNED_OUT, standing, whoOf, type CommunityStatus } from './community'
import { CommunitySignIn } from './CommunitySignIn'

const readStatus = () => call<CommunityStatus>('community.status')

function useCommunity(): [CommunityStatus | null, (s: CommunityStatus) => void] {
  const [status, setStatus] = useState<CommunityStatus | null>(null)
  useEffect(() => {
    let live = true
    readStatus().then((s) => { if (live) setStatus(s) },
      (e: Error) => { noted('Could not read the community sign-in')(e); if (live) setStatus(SIGNED_OUT) })
    return () => { live = false }
  }, [])
  return [status, setStatus]
}

/** In the Report window. count: whether this report goes with your sign-in (off until you tick it, also right after
 *  signing in here: 2026-12-18, a report carries your name only by your choice). noted:
 *  the person wrote a note; without one the report earns no points (the site decides that from what is sent). */
export function ReportCommunityRow({ count, onCount, noted }:
  { count: boolean; onCount: (on: boolean) => void; noted: boolean }) {
  const [status, setStatus] = useCommunity()
  const [signing, setSigning] = useState(false)
  const toast = useToast()
  if (!status) return null
  return <>
    <ReportCommunityLine status={status} count={count} onCount={onCount} noted={noted}
      onSignIn={() => setSigning(true)} />
    {signing && <CommunitySignIn onClose={() => setSigning(false)} onSignedIn={(s) => {
      setSigning(false)
      setStatus(s)
      toast(t('app.community.signedIn', { who: whoOf(s) }))
    }} />}
  </>
}

/** What the Report window shows for a status: the box when signed in, else a line and Sign in. */
export function ReportCommunityLine({ status, count, onCount, noted, onSignIn }: { status: CommunityStatus
  count: boolean; onCount: (on: boolean) => void; noted: boolean; onSignIn: () => void }) {
  if (!status.signed_in) {
    return <div className="flex items-center gap-3 border-b border-line px-5 py-2">
      <p className="min-w-0 flex-1 text-sm text-dim">{t('app.community.reportNotSignedIn')}</p>
      <EButton small onClick={onSignIn}>{t('app.community.signIn')}</EButton>
    </div>
  }
  return <CheckRow checked={count} onChange={onCount} label={<span className="block break-normal">
    {t('app.community.reportBox', { who: whoOf(status) })}
    <span className="block text-sm text-dim">{standing(status)}</span>
    {!noted && <span className="block text-sm text-dim">{t('app.community.noNote')}</span>}</span>} />
}

/** In Settings > Help. */
export function SettingsCommunityRow() {
  const [status, setStatus] = useCommunity()
  const [signing, setSigning] = useState(false)
  const [busy, setBusy] = useState(false)
  const toast = useToast()
  if (!status) return <Row label={t('app.community.section')} sub={t('app.community.working')} />

  const signOut = () => {
    setBusy(true)
    call<CommunityStatus>('community.sign_out').then((s) => { setStatus(s); toast(t('app.community.signedOut')) },
      (e: Error) => toast(t('app.community.couldNotSignOut', { error: e.message })))
      .finally(() => setBusy(false))
  }
  const openPage = () => {
    call<{ url: string }>('community.page').then((r) => openLink(r.url))
      .catch((e: Error) => toast(t('app.community.couldNotOpen', { error: e.message })))
  }
  return <>
    <SettingsCommunityLine status={status} busy={busy} onSignIn={() => setSigning(true)} onSignOut={signOut}
      onOpenPage={openPage} />
    {signing && <CommunitySignIn onClose={() => setSigning(false)} onSignedIn={(s) => {
      setSigning(false)
      setStatus(s)
      toast(t('app.community.signedIn', { who: whoOf(s) }))
    }} />}
  </>
}

/** What Settings shows for a status: who you are, what your reports earn, and the buttons. */
export function SettingsCommunityLine({ status, busy, onSignIn, onSignOut, onOpenPage }: { status: CommunityStatus
  busy: boolean; onSignIn: () => void; onSignOut: () => void; onOpenPage: () => void }) {
  if (!status.signed_in) {
    return <Row label={t('app.community.notSignedIn')} sub={standing(status)}>
      <EButton small onClick={onSignIn}>{t('app.community.signIn')}</EButton>
    </Row>
  }
  return <Row label={t('app.community.signedInAs', { who: whoOf(status) })} sub={standing(status)}>
    <div className="flex shrink-0 flex-wrap justify-end gap-2">
      <EButton small onClick={onOpenPage}>{t('app.community.openPage')}</EButton>
      <EButton small kind="quiet" disabled={busy} onClick={onSignOut}>{t('app.community.signOut')}</EButton>
    </div>
  </Row>
}
