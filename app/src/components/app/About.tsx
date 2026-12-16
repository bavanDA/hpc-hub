import { BookOpen, Bug, Code, Server } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { EButton } from '../e/EButton'
import { openReport } from '../report/open'
import { noted } from '../report/recent'
import { Dialog } from '../ui/Dialog'
import { openLink } from './openLink'
import { useStoreBuild } from './storeBuild'
import { checkUpdates, openUpdateDialog, useUpdateState } from './updates'

export const DOCS = 'https://hpchub.staylazy.app'
export const SOURCE = 'https://github.com/bavanDA/hpc-hub'

export function AboutDialog({ onClose }: { onClose: () => void }) {
  const [version, setVersion] = useState('')
  useEffect(() => {
    call<{ version: string; fix?: number | null }>('app.version')
      .then((v) => setVersion(v.fix ? t('app.about.versionFix', { version: v.version, fix: v.fix }) : v.version))
        .catch(noted('Could not read the app version'))
  }, [])
  const link = (label: string, icon: typeof BookOpen, run: () => void) => (
    <EButton kind="plain" small icon={icon} onClick={run}>{label}</EButton>
  )
  return (
    <Dialog title="" onClose={onClose} width={400}>
      <div className="flex flex-col items-center gap-3 pb-6 text-center">
        <div className="grid size-20 place-items-center rounded-2xl border border-line">
          <Server size={40} strokeWidth={1.5} />
        </div>
        <h2 className="mt-2 text-xl font-semibold">HPC Hub</h2>
        {version && <span className="text-sm text-dim tabular-nums">{t('app.about.version', { version })}</span>}
        <p className="font-semibold">{t('app.about.motto')}</p>
        <p className="text-dim">{t('app.about.what')}</p>
        <UpdateLine onUpdate={() => { onClose(); openUpdateDialog() }} />
        <div className="mt-2 flex flex-wrap justify-center gap-2">
          {link(t('app.about.docs'), BookOpen, () => { void openLink(DOCS) })}
          {link(t('app.about.source'), Code, () => { void openLink(SOURCE) })}
          {link(t('app.about.report'), Bug, () => { onClose(); openReport({ kind: 'user' }) })}
        </div>
        <p className="text-sm text-dim">{t('app.about.license')}</p>
      </div>
    </Dialog>
  )
}

function UpdateLine({ onUpdate }: { onUpdate: () => void }) {
  const s = useUpdateState()
  const store = useStoreBuild()
  if (store) return <span className="text-sm text-dim">{t('app.update.fromStore')}</span>
  if (s.kind === 'available' || ((s.kind === 'downloading' || s.kind === 'installing') && s.version)) {
    return <EButton kind="primary" onClick={onUpdate}>{t('app.about.updateTo', { version: s.version })}</EButton>
  }
  return (
    <div className="flex flex-col items-center gap-1.5">
      <EButton kind="plain" small disabled={s.kind === 'checking'} onClick={() => { void checkUpdates() }}>
        {s.kind === 'checking' ? t('app.update.checking') : t('app.update.check')}</EButton>
      {s.kind === 'none' && <span className="text-sm text-dim">{t('app.about.newest')}</span>}
      {s.kind === 'error' && <span role="alert" className="text-sm text-bad">{s.text}</span>}
    </div>
  )
}
