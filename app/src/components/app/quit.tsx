import { useCallback, useEffect, useState, type ReactNode } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { Cluster, Session } from '../../types'
import type { State } from '../../types/clusters'
import { keepNow } from '../latex/kept'
import { noted } from '../report/recent'
import { AlertDialog } from '../ui/AlertDialog'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import { inTauri } from './platform'

const BUSY: State[] = ['Connecting VPN', 'Signing in', 'Approve Duo on your phone', 'Requesting compute node',
  'Disconnecting']
const IDLE: State[] = ['Disconnected', 'Error']
const ASK_MS = 2000  // a backend that does not answer never keeps the window open
const DISCONNECT_MS = 60_000
const INFO_MS = 3000  // what a reset removes, for its question: shown without it when the backend is slow
const RESET_MS = 60_000
const PERMISSION_MS = 300_000  // more, when it asks the system for permission (backend: ELEVATED_SECONDS)

/** p, or an Error saying what after ms. */
const within = <T,>(p: Promise<T>, ms: number, what: string) =>
  Promise.race([p, new Promise<T>((_, no) => setTimeout(() => no(new Error(what)), ms))])

type Named = { id: string; name: string }
/** What a reset keeps, when the backend doesn't say. */
const kept = () => [t('app.quit.keptKeys', { path: '~/.ssh' }), t('app.quit.keptFiles')]
type ResetInfo = { folders: string[]; clusters: string[]; kept: string[]; note?: string }
const isWindows = navigator.userAgent.includes('Windows')
const isMac = navigator.userAgent.includes('Mac')
const needsHelper = isWindows || isMac  // the VPN helper is a system service there
let quitting = false

async function sessions(keep: (s: Session) => boolean): Promise<Named[]> {
  const late = new Promise<Named[]>((ok) => setTimeout(() => ok([]), ASK_MS))
  const list = Promise.all([call<Cluster[]>('clusters.list'), call<Session[]>('sessions.list')]).then(([cs, ss]) =>
    ss.filter(keep).map((s) => ({ id: s.id, name: cs.find((c) => c.id === s.id)?.name ?? s.id })))
  return Promise.race([list.catch(() => []), late])  // quiet: rpc.ts keeps the failed call
}
const busy = () => sessions((s) => BUSY.includes(s.state))
const active = () => sessions((s) => !IDLE.includes(s.state))
const names = (list: Named[]) => list.map((s) => s.name).join(', ')

/** Quit, the menu's two quits, and the question when the window is closed during a login. */
export function useQuit() {
  const toast = useToast()
  const [dialog, setDialog] = useState<ReactNode>(null)
  const close = useCallback(() => setDialog(null), [])

  const leave = useCallback(async () => {
    quitting = true
    const { getCurrentWindow } = await import('@tauri-apps/api/window')
    await getCurrentWindow().destroy()
  }, [])

  // The storage doesn't take what you typed in Papers, and closing would lose it
  const askLost = useCallback(() => {
    quitting = false
    setDialog(<AlertDialog title={t('app.quit.notKeptAsk')} keep={t('app.quit.keepOpen')} act={t('app.quit.quit')}
      onAct={leave} onClose={close}><p>{t('app.quit.notKept')}</p></AlertDialog>)
  }, [close, leave])

  const end = useCallback(async () => {
    if (!inTauri) { setDialog(null); toast(t('app.quit.onlyInApp')); return }
    quitting = true
    if (await keepNow()) await leave()
    else askLost()
  }, [askLost, leave, toast])

  const askBusy = useCallback((list: Named[]) => setDialog(
    <Dialog title={t('app.quit.stillConnecting')} onClose={close} width={420} actions={<>
      <Button onClick={close}>{t('app.quit.keepOpen')}</Button>
      <Button kind="primary" onClick={() => {
        Promise.all(list.map((s) => call('clusters.cancel', { cluster: s.id })
          .catch(() => {}))).finally(end)  // quiet: rpc.ts keeps it; quitting goes on
      }}>{t('app.quit.quit')}</Button>
    </>}>
      <p>{t(list.length > 1 ? 'app.quit.signingInMany' : 'app.quit.signingInOne', { names: names(list) })}</p>
    </Dialog>), [close, end])

  const quit = useCallback(async () => {
    const list = await busy()
    if (list.length) askBusy(list)
    else await end()
  }, [askBusy, end])

  const disconnectAndQuit = useCallback(async () => {
    const list = await active()
    if (!list.length) { await end(); return }
    const go = async () => {
      setDialog(<Dialog title={t('app.quit.disconnecting')} onClose={() => {}} width={420}
        actions={<Button onClick={end}>{t('app.quit.quitNow')}</Button>}>
        <div className="flex items-center gap-3"><Spinner size={20} /><p>{names(list)}</p></div>
      </Dialog>)
      await Promise.all(list.map((s) => call('clusters.disconnect', { cluster: s.id })
        .catch(() => {})))  // quiet: rpc.ts keeps it; quitting goes on
      const until = Date.now() + DISCONNECT_MS
      while (Date.now() < until && (await active()).length) await new Promise((ok) => setTimeout(ok, 500))
      await end()
    }
    setDialog(
      <Dialog title={t('app.quit.disconnectAsk')} onClose={close} width={460} actions={<>
        <Button onClick={close}>{t('app.quit.keepRunning')}</Button>
        <Button kind="danger-solid" onClick={go}>{t('app.quit.disconnectQuit')}</Button>
      </>}>
        <p>{t('app.quit.disconnectText', { names: names(list) })}</p>
      </Dialog>)
  }, [close, end])

  // Settings > Reset HPC Hub and Uninstall HPC Hub: asked first, every cluster disconnected, then the backend
  // forgets the logins (and starts the uninstall), and the window quits; the folders go once it has closed.
  // The question shows at once: what the backend lists comes into it when it answers (it once waited for that
  // answer first, so a slow backend showed nothing at all: 2026-11-22, "I click on this and still nothing happened").
  const resetAndQuit = useCallback(async (kind: 'reset' | 'uninstall') => {
    let erase = true
    let open = true  // the question is still up
    let note = ''  // the permission the reset asks for, once the question says so
    const run = async () => {
      open = false
      setDialog(<Dialog title={kind === 'reset' ? t('app.quit.resetting') : t('app.quit.uninstalling')} onClose={() => {}} width={420}>
        <div className="flex items-center gap-3"><Spinner size={20} /><p>{t('app.quit.removing')}</p></div>
      </Dialog>)
      const list = await active()
      await Promise.all(list.map((s) => call('clusters.disconnect', { cluster: s.id })
        .catch(() => {})))  // quiet: rpc.ts keeps it; the reset goes on
      const until = Date.now() + DISCONNECT_MS
      while (list.length && Date.now() < until && (await active()).length) await new Promise((ok) => setTimeout(ok, 500))
      try {
        await within(call(kind === 'reset' ? 'app.reset' : 'app.uninstall', kind === 'reset' ? { asked: !!note } : { erase }),
          RESET_MS + (kind === 'reset' && note ? PERMISSION_MS : 0),
          t('app.quit.noAnswer'))
      } catch (e) {
        setDialog(<Dialog title={kind === 'reset' ? t('app.quit.couldNotReset') : t('app.quit.couldNotUninstall')} onClose={close}
          width={440} actions={<Button kind="primary" onClick={close}>{t('common.ok')}</Button>}>
          <p>{(e as Error).message}</p></Dialog>)
        return
      }
      if (inTauri) { await keepNow(); await leave() } else await end()  // the reset is done: nothing to ask
    }
    const shut = () => { open = false; close() }
    const ask = (info: ResetInfo | null) => {
      const what = <>
        <p className="pt-1 text-sm">{t('app.quit.removed')}</p>
        <ul className="list-disc pl-5 text-sm">
          <li>{info?.clusters.length ? t('app.quit.loginsFor', { clusters: info.clusters.join(', ') })
            : t('app.quit.logins')}</li>
          <li>{t('app.quit.settings')}
            {info?.folders.length ? <span className="block font-mono text-xs text-dim">{info.folders.join('  ')}</span>
              : null}</li>
        </ul>
        <p className="pt-3 text-sm text-dim">{t('app.quit.kept', { list: (info?.kept ?? kept()).join('; ') })}</p>
        {kind === 'reset' && info?.note ? <p className="pt-3 text-sm">{info.note}</p> : null}
      </>
      setDialog(kind === 'reset'
        ? <AlertDialog title={t('app.quit.resetAsk')} keep={t('app.quit.keepAll')} act={t('app.quit.resetQuit')} onAct={run}
            onClose={shut}>
            <p>{t('app.quit.resetText')}</p>
            {what}
          </AlertDialog>
        : <AlertDialog title={t('app.quit.uninstallAsk')} keep={t('app.quit.keepHub')} act={t('app.quit.uninstall')}
            onAct={run} onClose={shut}>
            <p>{t(isWindows ? 'app.quit.uninstallWindows' : isMac ? 'app.quit.uninstallMac' : 'app.quit.uninstallText')}
              {needsHelper ? ` ${t('app.quit.helperToo')}` : ''}</p>
            <label className="mt-1 flex items-start gap-2 text-text">
              <input type="checkbox" defaultChecked className="mt-1" onChange={(e) => { erase = e.target.checked }} />
              <span>{t('app.quit.erase')}</span>
            </label>
            {what}
          </AlertDialog>)
    }
    ask(null)
    const info = await within(call<ResetInfo>('app.reset_info'), INFO_MS, 'no answer')
      .catch(noted('Could not read what a reset removes', null))
    if (!open || !info) return
    note = info.note ?? ''
    ask(info)
  }, [close, end, leave])

  // The window's close button (ours, or the system's on macOS) and Alt+F4
  useEffect(() => {
    if (!inTauri) return
    let stop: (() => void) | undefined
    let gone = false
    import('@tauri-apps/api/window').then(({ getCurrentWindow }) => getCurrentWindow().onCloseRequested(async (e) => {
      if (quitting) return
      const list = await busy()
      if (list.length) { e.preventDefault(); askBusy(list) }
      else {
        quitting = true
        if (!await keepNow()) { e.preventDefault(); askLost() }
      }
    })).then((un) => { if (gone) un(); else stop = un })
    return () => { gone = true; stop?.() }
  }, [askBusy, askLost])

  return { quit, disconnectAndQuit, resetAndQuit, dialog }
}
