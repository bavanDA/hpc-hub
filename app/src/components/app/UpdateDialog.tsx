// A new version: what's in it, and one button that downloads, installs and restarts. Errors stay here with a way
// to get the installer by hand.
import { Download, TriangleAlert } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { Bar } from '../backup/Bar'
import { EButton } from '../e/EButton'
import { EDialog } from '../e/EDialog'
import { MainButton } from '../e/MainButton'
import { useToast } from '../useToast'
import { openLink } from './openLink'
import { storeBuild } from './storeBuild'
import { onUnfinished, unfinishedUpdate } from './unfinishedUpdate'
import { installUpdate, reinstall, RELEASES, setOpener, startUpdateChecks, useUpdateState } from './updates'
import { restartNote } from './windowRestart'

const mb = (n: number) => t('app.update.mb', { n: Math.round(n / 1_000_000) })

export function UpdateDialog({ onClose }: { onClose: () => void }) {
  const s = useUpdateState()
  const busy = s.kind === 'downloading' || s.kind === 'installing'
  const version = 'version' in s ? s.version : undefined
  const notes = 'notes' in s ? s.notes : ''
  return (
    <EDialog title={version ? t('app.update.titleVersion', { version }) : t('app.update.title')} icon={Download}
      onClose={busy ? () => {} : onClose}
      actions={s.kind === 'error'
        ? <div className="flex w-full gap-2">
            <EButton kind="plain" className="h-11 flex-1" onClick={() => openLink(RELEASES)}>{t('app.update.byHand')}</EButton>
            {version && <EButton kind="primary" className="h-11 flex-1" onClick={installUpdate}>{t('common.retry')}</EButton>}
          </div>
        : <MainButton disabled={busy || s.kind !== 'available'} onClick={installUpdate}>
            {s.kind === 'downloading' ? t('app.update.downloading') : s.kind === 'installing' ? t('app.update.installing')
              : t('app.update.updateRestart')}
          </MainButton>}>
      <div className="flex flex-col gap-3 px-5">
        <p>{t('app.update.ready')}</p>
        {notes && <p className="max-h-48 overflow-auto rounded-lg bg-soft px-3 py-2 text-sm whitespace-pre-wrap">{notes}</p>}
        <p className="text-sm text-dim">{t('app.update.keepsRunning')}</p>
        {s.kind === 'downloading' && <div className="flex flex-col gap-1.5">
          <Bar value={s.total ? s.done / s.total : 0} label={t('app.update.download')} />
          <span className="text-sm text-dim tabular-nums">{s.total ? t('app.update.of', { done: mb(s.done), total: mb(s.total) }) : mb(s.done)}</span>
        </div>}
        {s.kind === 'installing' && <p className="text-sm text-dim">{t('app.update.restartsSoon')}</p>}
        {s.kind === 'error' && <p role="alert" className="flex items-start gap-2 rounded-lg bg-bad-bg px-3 py-2
          font-semibold text-bad"><TriangleAlert size={16} className="mt-0.5 shrink-0" />{s.text}</p>}
      </div>
    </EDialog>
  )
}

/** Mounted once in App: checks for updates and shows the window when asked; says when the window came back. */
export function UpdateChecker() {
  const toast = useToast()
  const [open, setOpen] = useState(false)
  useEffect(() => {
    setOpener(() => setOpen(true))
    startUpdateChecks((version) => toast(t('app.update.readyToast', { version }),
      { action: { label: t('app.update.update'), run: () => setOpen(true) } }))
    void restartNote().then((note) => { if (note) toast(note, { stay: true }) })  // the window came back from a crash
    // an update that left an older backend in place: said once, from app.version or a method it doesn't have yet;
    // Install again puts this version in again from here (no download page, which offers the release, not the beta)
    // (the Store build: the Store installs it again, so no button)
    const off = onUnfinished((note) => toast(note, storeBuild() ? { kind: 'error' } : { kind: 'error',
      action: { label: t('app.update.again'), run: () => { void reinstall() } } }))
    void unfinishedUpdate()
    return () => { setOpener(null); off() }
  }, [toast])
  return open ? <UpdateDialog onClose={() => setOpen(false)} /> : null
}
