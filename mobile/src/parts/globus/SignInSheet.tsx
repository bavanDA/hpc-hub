// Globus sign-in on the phone: open the Globus page in the browser, sign in and Allow, copy the code it shows,
// come back and paste it. Coming back with a code copied fills it in.
import { ClipboardPaste, ExternalLink } from 'lucide-react'
import { useEffect, useState } from 'react'

import { openSystem } from '@shared/components/app/openLink'
import { looksLikeCode, pastedCode } from '@shared/components/globus/format'
import { Spinner } from '@shared/components/ui/Spinner'
import { t } from '@shared/i18n'
import { call } from '@shared/rpc'
import type { GlobusStatus, Login } from '@shared/types/globus'
import { Button, Dialog, Field, MainButton } from '../../ui'

const read = () => navigator.clipboard.readText().catch(() => '')

function steps(login: Login): [string, string][] {
  const second: [string, string] = login.domain
    ? [t('phone.globus.signIn.domainTitle', { domain: login.domain }),
      t('phone.globus.signIn.domainText', { what: login.what || t('phone.globus.signIn.thisCluster'), domain: login.domain })]
    : login.fresh ? [t('phone.globus.signIn.freshTitle'), t('phone.globus.signIn.freshText')]
      : [t('phone.globus.signIn.allowTitle'),
        t('phone.globus.signIn.allowText', { what: login.what || t('phone.globus.signIn.yourClusters') })]
  return [[t('phone.globus.signIn.openTitle'), t('phone.globus.signIn.openText')], second,
    [t('phone.globus.signIn.copyTitle'), t('phone.globus.signIn.copyText')]]
}

/** start: globus.login_url (a fresh sign-in) or globus.consent_url (what the collections want). */
export function SignInSheet({ start, cluster = '', onClose, onDone }:
  { start: 'globus.login_url' | 'globus.consent_url'; cluster?: string; onClose: () => void; onDone: (s: GlobusStatus) => void }) {
  const [login, setLogin] = useState<Login | null>(null)
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    call<Login>(start, start === 'globus.consent_url' && cluster ? { cluster } : {})
      .then(setLogin).catch((e: Error) => setError(e.message))
  }, [start, cluster])

  // back from the browser with the code copied: fill it in
  useEffect(() => {
    const back = () => {
      if (document.visibilityState !== 'visible' || code) return
      read().then((got) => looksLikeCode(got) && setCode(got.trim()))
    }
    document.addEventListener('visibilitychange', back)
    return () => document.removeEventListener('visibilitychange', back)
  }, [code])

  const clean = pastedCode(code)
  const finish = () => {
    if (!login || !clean || busy) return
    setBusy(true)
    setError('')
    call<GlobusStatus>('globus.finish_login', { login_id: login.id, code })
      .then(onDone).catch((e: Error) => { setError(e.message); setBusy(false) })
  }
  const fresh = !login || login.fresh || !!login.domain

  return (
    <Dialog title={fresh ? t('phone.globus.signIn.signInTitle') : t('phone.globus.signIn.allowGlobus')} onClose={onClose}
      actions={<MainButton disabled={!clean || busy} onClick={finish}>
        {busy && <Spinner size={16} />}{fresh ? t('phone.globus.signIn.signIn') : t('common.done')}</MainButton>}>
      <div className="px-5">
      {!login ? (
        <div className="grid h-40 place-items-center">{error ? <p className="text-bad">{error}</p> : <Spinner size={28} />}</div>
      ) : (
        <div className="flex flex-col gap-4">
          <ol className="flex flex-col gap-3">
            {steps(login).map(([title, text], i) => (
              <li key={title} className="flex gap-3">
                <span className="grid size-7 shrink-0 place-items-center rounded-full border border-line-strong
                  text-sm font-semibold">{i + 1}</span>
                <span className="min-w-0"><span className="block font-semibold">{title}</span>
                  <span className="block text-sm text-dim">{text}</span></span>
              </li>
            ))}
          </ol>
          <Button icon={ExternalLink} onClick={() => openSystem(login.url)}>{t('phone.globus.signIn.openTitle')}</Button>
          <div className="flex items-end gap-2">
            <div className="min-w-0 flex-1">
              <Field label={t('phone.globus.signIn.code')} value={code} placeholder={t('phone.globus.signIn.placeholder')}
                autoCapitalize="none" autoCorrect="off" spellCheck={false} onChange={(e) => setCode(e.target.value)} />
            </div>
            <Button icon={ClipboardPaste} className="mb-2" onClick={() => read().then((got) => got && setCode(got.trim()))}>
              {t('phone.globus.signIn.paste')}</Button>
          </div>
          {error && <p className="text-sm text-bad">{error}</p>}
        </div>
      )}
      </div>
    </Dialog>
  )
}
