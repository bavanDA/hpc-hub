import { Copy, ExternalLink } from 'lucide-react'

import { t } from '../../i18n'
import type { Cluster } from '../../types/clusters'
import { openLink } from '../app/openLink'
import { EButton } from '../e/EButton'
import { EDialog } from '../e/EDialog'
import { MainButton } from '../e/MainButton'
import { Row } from '../e/Row'
import { Section } from '../e/Section'
import { useToast } from '../useToast'
import { shortName } from './loginCopy'

function host(url: string) {
  try { return new URL(url).hostname } catch { return url }  // quiet: not an address: shown as it is
}

export function AuthenticatorHelp({ cluster: c, onClose }: { cluster: Cluster; onClose: () => void }) {
  const toast = useToast()
  const url = c.code_setup ?? ''
  const site = host(url)
  const short = shortName(c)
  const signIn = c.code_sign_in || t('clusters.authenticator.signIn', { name: short })
  const steps: [string, string][] = [
    [t('clusters.authenticator.install'), t('clusters.authenticator.installSub')],
    [url ? t('clusters.authenticator.openSite', { site }) : t('clusters.authenticator.openAccountPage'), signIn],
    [t('clusters.authenticator.scan'), t('clusters.authenticator.scanSub')],
    [t('clusters.authenticator.wait'), t('clusters.authenticator.waitSub', { name: short })],
    [t('clusters.authenticator.connect'), t('clusters.authenticator.connectSub', { name: short })],
  ]
  const tips: [string, string][] = [
    [t('clusters.authenticator.fresh'), t('clusters.authenticator.freshSub')],
    [t('clusters.authenticator.clock'), t('clusters.authenticator.clockSub')],
    [t('clusters.authenticator.guess'), t('clusters.authenticator.guessSub', { name: short })],
    [t('clusters.authenticator.never'), t('clusters.authenticator.neverSub')],
  ]
  async function copy() {
    try { await navigator.clipboard.writeText(url); toast(t('clusters.authenticator.linkCopied')) } catch { toast(url) }  // quiet: the link shown to copy by hand
  }
  return (
    <EDialog title={t('clusters.authenticator.title', { name: c.name })} width={560} onClose={onClose} actions={url && <>
      <EButton icon={Copy} onClick={copy}>{t('clusters.authenticator.copyLink')}</EButton>
      <MainButton className="flex-1" onClick={() => openLink(url)}>
        {t('clusters.authenticator.openSite', { site })}<ExternalLink size={16} /></MainButton>
    </>}>
      <p className="px-5 pb-1 text-dim">{t('clusters.authenticator.intro', { name: short })}</p>
      <Section>
        {steps.map(([title, sub], i) => (
          <Row key={i} label={<span className="flex gap-3"><span className="w-4 shrink-0 font-semibold text-dim
            tabular-nums">{i + 1}</span>{title}</span>} sub={<span className="block pl-7">{sub}</span>} />
        ))}
      </Section>
      <Section title={t('clusters.authenticator.refused')}>
        {tips.map(([title, sub]) => <Row key={title} label={title} sub={sub} />)}
      </Section>
    </EDialog>
  )
}
