// The phone's notifications and its stay-connected service, for the whole app (mounted once in App.tsx).
// Staying connected is on unless you turned it off (docs/design/android.md, "Staying connected").
// What to tell you comes from the shared code: Duo and connected (app/notify.ts), node time, jobs that end and
// copies (app/watch.ts), plus agent answers (code/ask.ts). This file decides how: only the kinds you keep on in
// Settings, nothing while you're already looking at the place it's about, and tapping one opens that place.
import { createElement, useEffect, useRef, useState, useSyncExternalStore } from 'react'

import { shortName } from '@shared/components/clusters/loginCopy'
import { setNotifier, useSessionNotifications, type Notice, type NoticeKind } from '@shared/components/app/notify'
import { useWatch } from '@shared/components/app/watch'
import type { Page } from '@shared/components/app/pages'
import { useBackupAlertWatch } from '@shared/components/backup/alerts'
import { agentName, isRunning, useAsks } from '@shared/components/code/ask'
import { useClusters } from '@shared/components/clusters/store'
import { t, type TextKey } from '@shared/i18n'
import { placeOf, usePhoneNav, type Place } from '../nav'
import { ConfirmSheet } from '../ui'
import { watchAway } from './away'
import { keepAlive } from './native'

// -- your choices, kept on this phone ----------------------------------------------------------------------------
/** Each kind with its name's key (Settings looks it up when shown). */
export const KINDS: [NoticeKind, TextKey][] = [['duo', 'phone.watch.kinds.duo'],
  ['connected', 'phone.watch.kinds.connected'], ['node', 'phone.watch.kinds.node'], ['job', 'phone.watch.kinds.job'],
  ['copy', 'phone.watch.kinds.copy'], ['ask', 'phone.watch.kinds.ask'], ['backup', 'phone.watch.kinds.backup'],
  ['backup_done', 'phone.watch.kinds.backupDone']]

// keepAsked: you chose keep yourself (Settings, or the old first-time question); until then it is on
export type PhonePrefs = { notify: boolean; kinds: Record<NoticeKind, boolean>; keep: boolean; asked: boolean
  keepAsked: boolean }

const KEY = 'hpchub.phone'
const STOP_AFTER_MS = 15_000  // nothing connected this long: the stay-connected service stops

function load(): PhonePrefs {
  const kinds = Object.fromEntries(KINDS.map(([k]) => [k, true])) as Record<NoticeKind, boolean>
  const base: PhonePrefs = { notify: true, kinds, keep: true, asked: false, keepAsked: false }
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) ?? 'null') as Partial<PhonePrefs> | null
    if (!saved) return base
    // before it was on by default, a "no" was only a no when you were asked (or chose it)
    const keep = saved.keepAsked ? saved.keep !== false : true
    return { ...base, ...saved, keep, kinds: { ...kinds, ...saved.kinds } }
  } catch {
    return base  // private storage: the defaults, for this run
  }
}

let prefs = load()
const subs = new Set<() => void>()

export function usePhonePrefs(): PhonePrefs {
  return useSyncExternalStore((fn) => { subs.add(fn); return () => subs.delete(fn) }, () => prefs)
}

export function setPhonePrefs(change: Partial<PhonePrefs>) {
  prefs = { ...prefs, ...change }
  try { localStorage.setItem(KEY, JSON.stringify(prefs)) } catch { /* kept for this run */ }
  subs.forEach((fn) => fn())
}

// -- Android's permission ----------------------------------------------------------------------------------------
const plugin = () => import('@tauri-apps/plugin-notification')
const inApp = '__TAURI_INTERNALS__' in window

export async function notificationsAllowed(): Promise<boolean> {
  if (!inApp) return new URLSearchParams(location.search).has('allowed')  // design work: ?allowed
  return (await plugin()).isPermissionGranted()
}

/** Asks Android (the system's own dialog). False when you said no; then only Android's app settings can change it. */
export async function askForNotifications(): Promise<boolean> {
  setPhonePrefs({ asked: true })
  if (!inApp) return false
  const n = await plugin()
  if (await n.isPermissionGranted()) return true
  return (await n.requestPermission()) === 'granted'
}

// -- showing one -------------------------------------------------------------------------------------------------
const CHANNEL = 'hpchub'
const RECENT_MS = 3 * 60_000  // the same notice twice in a row (two watchers saw the same thing): once is enough

let channel: Promise<void> | null = null
const recent = new Map<string, number>()
let shownPlace: Place | null = null  // where you are in the app, for "already looking at it"

function lookingAt(about: Notice): boolean {
  if (document.visibilityState !== 'visible' || !document.hasFocus()) return false
  if (about.kind === 'duo') return true  // the Duo screen covers every page
  const there = placeOf(about.page, about.params)
  return !!shownPlace && shownPlace.page === there.page
    && (shownPlace.params.tab === 'backup') === (there.params.tab === 'backup')
}

/** False: it couldn't be shown (notifications are off here or in Android), so it isn't told yet. */
async function phoneNotify(title: string, body: string, about?: Notice): Promise<boolean> {
  if (!inApp || !prefs.notify) return false
  if (about && !prefs.kinds[about.kind]) return false
  if (about ? lookingAt(about) : document.visibilityState === 'visible' && document.hasFocus()) return true
  const n = await plugin()
  if (!(await n.isPermissionGranted())) return false  // never asked from the background: the first-time sheet does that
  const key = `${title}\n${body}`
  const now = Date.now()
  if ((recent.get(key) ?? 0) > now - RECENT_MS) return true
  recent.set(key, now)
  channel ??= n.createChannel({ id: CHANNEL, name: 'HPC Hub', description: t('phone.watch.channel'),
    importance: n.Importance.High }).catch(() => {})
  await channel
  n.sendNotification({ title, body, channelId: CHANNEL, autoCancel: true,
    extra: about ? { page: about.page, params: about.params ?? {} } : {} })
  return true
}

// -- the part in the app ----------------------------------------------------------------------------------------
function useAskNotifications() {
  const { asks } = useAsks()
  const was = useRef(new Map<string, boolean>())  // ask id: still running
  useEffect(() => {
    for (const a of asks) {
      const running = isRunning(a)
      if (was.current.get(a.status.id) && !running) {
        const file = a.status.path.split('/').pop() || a.status.path
        const ok = a.status.state === 'done'
        phoneNotify(t(ok ? 'phone.watch.answered' : 'phone.watch.didntFinish', { agent: agentName(a.status.agent) }),
          ok ? file : a.status.detail || file,
          { kind: 'ask', page: 'code', params: { cluster: a.cluster, path: a.status.path, ask: a.status.id } })
          .catch(() => {})
      }
      was.current.set(a.status.id, running)
    }
  }, [asks])
}

/** The stay-connected service: on while you want it and a cluster is connected (or connecting, or waiting for the
 *  network to connect again by itself), naming the clusters. Nothing connected: it stops, and so does the
 *  notification. */
function useKeepAlive(keep: boolean) {
  const { clusters, sessions } = useClusters()
  const names = Object.fromEntries((clusters ?? []).map((c) => [c.id, shortName(c)]))
  const up = Object.values(sessions)
    .filter((s) => s.state !== 'Disconnected' && (s.state !== 'Error' || s.reconnecting))
  const connected = up.filter((s) => s.connected).map((s) => names[s.id] ?? s.id)
  const back = up.every((s) => s.state === 'Error')  // only drops, waiting for the network
  const list = (connected.length ? connected : up.map((s) => names[s.id] ?? s.id))
  const verb: TextKey = connected.length ? 'phone.watch.connectedTo'
    : back ? 'phone.watch.reconnectingTo' : 'phone.watch.connectingTo'
  const text = !up.length ? '' : t(verb, { list: list.length > 1
    ? t('phone.watch.listAnd', { some: list.slice(0, -1).join(', '), last: list[list.length - 1] }) : list[0] })
  const on = keep && !!text
  useEffect(() => {
    if (!inApp) return
    if (on) {
      keepAlive(true, text).catch(() => {})  // Settings shows the error when you turn it on
      return
    }
    // a drop is "Error" for a moment before it waits to connect again: stopping then would mean starting again from
    // the background, which Android refuses
    const stop = setTimeout(() => keepAlive(false).catch(() => {}), STOP_AFTER_MS)
    return () => clearTimeout(stop)
  }, [on, text])
}

/** Mount once, inside the nav provider. Shows the first-time question about notifications, too. */
export function PhoneWatch() {
  const { place, go } = usePhoneNav()
  const p = usePhonePrefs()
  const { sessions } = useClusters()
  const [explain, setExplain] = useState(false)
  shownPlace = place

  useEffect(() => {
    setNotifier(phoneNotify)
    watchAway()  // out of sight, the network, the notification's Disconnect (parts/away.ts)
    return () => setNotifier(null)
  }, [])
  useSessionNotifications()
  useWatch()  // node time, jobs and copies, wherever you are in the app
  useAskNotifications()
  useBackupAlertWatch()  // scratch files about to be deleted (the last check's numbers)
  useKeepAlive(p.keep)

  // tapping a notification: the place it's about
  useEffect(() => {
    if (!inApp) return
    let stop: (() => void) | undefined
    plugin().then((n) => n.onAction((e) => {
      const extra = e.notification?.extra as { page?: string; params?: Record<string, string> } | undefined
      if (extra?.page) go(extra.page as Page, extra.params ?? {})
    })).then((l) => { stop = () => l.unregister() }).catch(() => {})
    return () => stop?.()
  }, [go])

  // the first time a cluster connects, ask once (with words first, then Android's own dialog)
  const anyUp = Object.values(sessions).some((s) => s.connected)
  useEffect(() => {
    if (!anyUp || !p.notify || p.asked || !inApp) return
    notificationsAllowed().then((ok) => { if (ok) setPhonePrefs({ asked: true }); else setExplain(true) })
      .catch(() => {})
  }, [anyUp, p.notify, p.asked])

  if (!explain) return null
  return createElement(ConfirmSheet, {
    title: t('phone.watch.askTitle'), text: t('phone.watch.explain'), keep: t('phone.watch.notNow'),
    confirm: t('phone.watch.allow'),
    onConfirm: () => { askForNotifications().catch(() => {}) },
    onClose: () => { setExplain(false); setPhonePrefs({ asked: true }) },
  })
}
