import { Check, Copy, SquareTerminal } from 'lucide-react'
import { useState } from 'react'

import { t } from '../../../i18n'
import { useGo } from '../../../nav'
import { call } from '../../../rpc'
import { copyText } from '../../app/clipboard'
import { EButton } from '../../e/EButton'
import { Spinner } from '../../ui/Spinner'
import { setDraft } from './draft'
import { useTrust } from './useTrust'

const tabs = () => import('../../terminals/tabs')

export type Target = { host: string; port: number; user: string; key: string }

/** The key isn't on the server yet: a Terminal tab where you type the server's password (HPC Hub never sees it), or
 *  the line to put in ~/.ssh/authorized_keys yourself. */
export function PutKey({ target, publicKey }: { target: Target; publicKey: string }) {
  const go = useGo()
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState('')
  const { trusted, ask } = useTrust()

  const openTerminal = () => {
    setBusy(true)
    setError('')
    trusted(target)  // your password goes only to a server whose key you know
      .then((yes) => yes ? call<{ argv: string[]; title: string }>('servers.copy_key_terminal', target) : null)
      .then(async (r) => {
        if (!r) return;
        (await tabs()).openCommand(r.title, r.argv)
        setDraft({ left: true })  // the window comes back on Clusters, asking to press Add server again
        go('terminals')
      })
      .catch((e: Error) => setError(e.message))
      .finally(() => setBusy(false))
  }
  const copy = () => copyText(publicKey).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500) })
    .catch((e: Error) => setError(e.message))

  return (
    <div>
      <h3 className="pb-1.5 text-sm font-semibold text-dim">{t('clusters.addServer.putTitle')}</h3>
      <div className="rounded-lg border border-line bg-card">
        <div className="flex items-center gap-3 px-3.5 py-2.5">
          <div className="min-w-0 flex-1">
            <div className="font-semibold">{t('clusters.addServer.putPassword')}</div>
            <div className="text-sm text-dim">{t('clusters.addServer.putPasswordText')}</div>
          </div>
          <EButton small icon={busy ? undefined : SquareTerminal} disabled={busy} onClick={openTerminal}>
            {busy && <Spinner size={14} />}{t('clusters.addServer.openTerminal')}</EButton>
        </div>
        <div className="flex items-start gap-3 border-t border-line px-3.5 py-2.5">
          <div className="min-w-0 flex-1">
            <div className="font-semibold">{t('clusters.addServer.putYourself')}</div>
            <div className="text-sm text-dim">{t('clusters.addServer.putYourselfText')}</div>
            <code className="mt-1.5 block rounded-md bg-pill px-2.5 py-1.5 font-mono text-xs break-all text-dim select-text">
              {publicKey}</code>
          </div>
          <EButton small icon={copied ? Check : Copy} onClick={copy}>
            {copied ? t('common.copied') : t('common.copy')}</EButton>
        </div>
      </div>
      {error && <p className="pt-1.5 text-sm text-bad">{error}</p>}
      {ask}
    </div>
  )
}
