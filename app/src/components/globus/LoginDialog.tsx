import { Copy, ExternalLink } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { GlobusStatus, Login } from '../../types/globus'
import { copyText, readText } from '../app/clipboard'
import { openLink } from '../app/openLink'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { List } from '../ui/List'
import { Spinner } from '../ui/Spinner'
import { Field } from './Field'
import { looksLikeCode, pastedCode } from './format'
import { LoginStep } from './LoginStep'

function second(login: Login): [string, string] {
  if (login.domain) return [t('clusters.globus.login.domainTitle', { domain: login.domain }),
    t('clusters.globus.login.domainText', { what: login.what || t('clusters.globus.login.thisCluster'), domain: login.domain })]
  if (login.fresh) return [t('clusters.globus.login.freshTitle'), t('clusters.globus.login.freshText')]
  return [t('clusters.globus.login.allowTitle'),
    t('clusters.globus.login.allowText', { what: login.what || t('clusters.globus.login.yourClusters') })]
}

/** start: globus.login_url (a fresh sign-in) or globus.consent_url (what the collections want). */
export function LoginDialog({ start, cluster = '', onClose, onDone }:
  { start: 'globus.login_url' | 'globus.consent_url'; cluster?: string; onClose: () => void; onDone: (s: GlobusStatus) => void }) {
  const [login, setLogin] = useState<Login | null>(null)
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    call<Login>(start, start === 'globus.consent_url' && cluster ? { cluster } : {})
      .then(setLogin).catch((e: Error) => setError(e.message))
  }, [start, cluster])

  // Coming back from the browser with the code copied: fill it in
  useEffect(() => {
    const back = () => {
      if (code) return
      readText().then((s) => looksLikeCode(s) && setCode(s.trim()))
    }
    window.addEventListener('focus', back)
    return () => window.removeEventListener('focus', back)
  }, [code])

  const clean = pastedCode(code)
  const finish = () => {
    if (!login || !clean || busy) return
    setBusy(true)
    setError('')
    call<GlobusStatus>('globus.finish_login', { login_id: login.id, code })
      .then(onDone)
      .catch((e: Error) => { setError(e.message); setBusy(false) })
  }
  const copy = () => login && copyText(login.url).then(() => {
    setCopied(true)
    setTimeout(() => setCopied(false), 1500)
  }, () => {})

  const fresh = !login || login.fresh || !!login.domain
  return (
    <Dialog title={fresh ? t('clusters.globus.login.signInTitle') : t('clusters.globus.login.allowAccessTitle')}
      onClose={onClose} width={520}
      actions={<>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button kind="suggested" disabled={!clean || busy} onClick={finish}>
          {busy && <Spinner size={14} />}{fresh ? t('clusters.globus.login.signIn') : t('common.done')}</Button>
      </>}>
      {!login ? (
        <div className="grid h-40 place-items-center">{error ? <p className="text-bad">{error}</p> : <Spinner />}</div>
      ) : (
        <div className="flex flex-col gap-4 pt-1">
          <List>
            <LoginStep n={1} title={t('clusters.globus.login.openTitle')} text={t('clusters.globus.login.openText')} />
            <LoginStep n={2} title={second(login)[0]} text={second(login)[1]} />
            <LoginStep n={3} title={t('clusters.globus.login.copyTitle')} text={t('clusters.globus.login.copyText')} />
          </List>
          <div className="flex items-center gap-2">
            <div title={login.url}
              className="h-9 min-w-0 flex-1 truncate rounded-md bg-pill px-3 font-mono text-sm leading-9 text-dim">
              {login.url}</div>
            <Button onClick={copy}><Copy size={16} />{copied ? t('common.copied') : t('common.copy')}</Button>
            <Button kind="suggested" onClick={() => openLink(login.url)}>
              <ExternalLink size={16} />{t('common.open')}</Button>
          </div>
          <label className="flex flex-col gap-1.5">
            <span className="text-sm font-semibold text-dim">{t('clusters.globus.login.codeLabel')}</span>
            <Field autoFocus value={code} placeholder={t('clusters.globus.login.codePlaceholder')}
              onChange={(e) => setCode(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && finish()} />
          </label>
          {error && <p className="text-sm text-bad">{error}</p>}
        </div>
      )}
    </Dialog>
  )
}
