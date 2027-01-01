import { Check, Copy } from 'lucide-react'
import { useState, type ReactNode } from 'react'

import { t } from '../../../i18n'
import type { HostKey } from '../../../types/clusters'
import { copyText } from '../../app/clipboard'
import { EButton } from '../../e/EButton'
import { EDialog } from '../../e/EDialog'
import { Spinner } from '../../ui/Spinner'

/** The command that shows a server's fingerprint on the server itself, and the one that forgets a key here. */
export const showCommand = (kind: string) =>
  `ssh-keygen -lf /etc/ssh/ssh_host_${/^(ecdsa|rsa)$/i.exec(kind)?.[0].toLowerCase() ?? 'ed25519'}_key.pub`
export const forgetCommand = (host: string, port: number) =>
  `ssh-keygen -R ${port === 22 ? host : `'[${host}]:${port}'`}`

function Fact({ label, mono, children }: { label: string; mono?: boolean; children: ReactNode }) {
  return (
    <div className="flex gap-3 border-t border-line px-3.5 py-2 first:border-t-0 max-sm:flex-col max-sm:gap-0.5">
      <dt className="w-32 shrink-0 text-sm text-dim">{label}</dt>
      <dd className={`min-w-0 flex-1 break-all select-text ${mono ? 'font-mono text-sm' : ''}`}>{children}</dd>
    </div>
  )
}

function CopyPrint({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  const copy = () => copyText(text).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500) })
    .catch(() => { /* quiet: no clipboard; the fingerprint can be selected */ })
  return <span className="mt-1 block font-sans"><EButton small icon={copied ? Check : Copy} onClick={copy}>
    {copied ? t('common.copied') : t('common.copy')}</EButton></span>
}

const Command = ({ text }: { text: string }) =>
  <code className="mt-1.5 block rounded-md bg-pill px-2.5 py-1.5 font-mono text-xs break-all select-text">{text}</code>

/** A server's key before the first sign-in: trust it or cancel. A key that changed, or that is marked as not to be
 *  trusted, has no button that trusts it. */
export function TrustKey({ name, found, busy = false, error = '', onTrust, onCancel }: {
  name?: string; found: HostKey; busy?: boolean; error?: string; onTrust: () => void; onCancel: () => void
}) {
  const K = 'clusters.addServer.trust'
  if (found.state !== 'new') {
    const changed = found.state === 'changed'
    return (
      <EDialog title={t(changed ? `${K}.changedTitle` : `${K}.revokedTitle`)} width={560} onClose={onCancel} actions={
        <EButton className="flex-1" onClick={onCancel}>{t('common.close')}</EButton>}>
        <div className="flex flex-col gap-3 px-5 pb-2">
          <p role="alert" className="font-semibold text-bad">{found.text}</p>
          <dl className="rounded-lg border border-line bg-card">
            <Fact label={t(`${K}.address`)}>{t(`${K}.addressPort`, { host: found.host, port: found.port })}</Fact>
            {found.trusted.map((k) => <Fact key={k.fingerprint} label={t(`${K}.before`)} mono>{k.kind} {k.fingerprint}</Fact>)}
            <Fact label={t(`${K}.now`)} mono>{found.kind} {found.fingerprint} <CopyPrint text={found.fingerprint} /></Fact>
          </dl>
          {changed && <div className="text-sm text-dim">{t(`${K}.forget`)}
            <Command text={forgetCommand(found.host, found.port)} /></div>}
        </div>
      </EDialog>
    )
  }
  return (
    <EDialog title={t(`${K}.title`)} width={560} onClose={onCancel} actions={<>
      <EButton className="flex-1" onClick={onCancel}>{t('common.cancel')}</EButton>
      <EButton kind="primary" className="flex-1" disabled={busy} onClick={onTrust}>
        {busy && <Spinner size={14} />}{t(`${K}.yes`)}</EButton>
    </>}>
      <div className="flex flex-col gap-3 px-5 pb-2">
        <p className="text-dim">{t(`${K}.first`)}</p>
        <dl className="rounded-lg border border-line bg-card">
          {name && <Fact label={t(`${K}.server`)}>{name}</Fact>}
          <Fact label={t(`${K}.address`)}>{found.host}</Fact>
          <Fact label={t(`${K}.port`)}>{found.port}</Fact>
          <Fact label={t(`${K}.kind`)}>{found.kind}</Fact>
          <Fact label={t(`${K}.fingerprint`)} mono>{found.fingerprint} <CopyPrint text={found.fingerprint} /></Fact>
        </dl>
        <div className="text-sm text-dim">
          <h3 className="font-semibold text-text">{t(`${K}.how`)}</h3>
          <p>{t(`${K}.howText`)}</p>
          <p className="pt-1.5">{t(`${K}.command`)}</p>
          <Command text={showCommand(found.kind)} />
        </div>
        {error && <p role="alert" className="text-sm text-bad">{error}</p>}
      </div>
    </EDialog>
  )
}
