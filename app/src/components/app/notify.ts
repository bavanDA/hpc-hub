import { useEffect, useRef } from 'react'

import { useEvent } from '../../hooks'
import { t } from '../../i18n'
import { call } from '../../rpc'
import type { Cluster, Session } from '../../types'
import { noted } from '../report/recent'
import { inTauri } from './platform'

export type NoticeKind = 'duo' | 'connected' | 'node' | 'job' | 'copy' | 'ask' | 'backup' | 'backup_done'
/** What a notification is about: its kind (the phone lets you turn kinds off) and the page tapping it opens. */
export type Notice = { kind: NoticeKind; page: string; params?: Record<string, string> }
type Notifier = (title: string, body: string, about?: Notice) => Promise<boolean | void>  // false: it couldn't show it

let allowed: Promise<boolean> | null = null
let custom: Notifier | null = null

/** Another way to show notifications (the phone's); null puts the desktop's back. */
export function setNotifier(fn: Notifier | null) {
  custom = fn
}

/** Whether it was shown: on the desktop none is while you are in the window, and what isn't also said on the screen has
 *  to wait. Never fails: one that could not be shown is kept for a bug report ("I was never told my job ended"). */
export async function notify(title: string, body: string, about?: Notice): Promise<boolean> {
  try {
    if (custom) return await custom(title, body, about) !== false
    if (!inTauri || document.hasFocus()) return false
    const n = await import('@tauri-apps/plugin-notification')
    allowed ??= n.isPermissionGranted().then((ok) => ok || n.requestPermission().then((p) => p === 'granted'))
    if (!await allowed) return false
    n.sendNotification({ title, body })
    return true
  } catch (e) {
    noted(`Could not show a notification (${about?.kind ?? 'other'})`)(e)
    return false
  }
}

export function useSessionNotifications() {
  const names = useRef<Record<string, string>>({})
  const states = useRef<Record<string, string>>({})
  useEffect(() => {
    call<Cluster[]>('clusters.list').then((cs) => { names.current = Object.fromEntries(cs.map((c) => [c.id, c.name])) })
      .catch(noted('Notifications: could not read the cluster names'))
    call<Session[]>('sessions.list').then((ss) => ss.forEach((s) => { states.current[s.id] ??= s.state }))
      .catch(noted('Notifications: could not read the sessions'))
  }, [])
  useEvent<Session>('session', (s) => {
    const was = states.current[s.id]
    states.current[s.id] = s.state
    if (was === s.state) return
    const name = names.current[s.id] ?? s.id
    if (s.state === 'Approve Duo on your phone') {
      notify(t('app.notify.approveDuo', { name }), s.detail ?? '', { kind: 'duo', page: 'clusters', params: { cluster: s.id } })
        .catch(() => {})  // quiet: notify() keeps its own failure
    } else if (s.state === 'Connected' && was) {
      notify(t('app.notify.connected', { name }),
        s.node ? t('app.notify.nodeJob', { node: s.node, job: s.job ?? '' }) : s.detail || t('app.notify.signedIn'),
        { kind: 'connected', page: 'clusters', params: { cluster: s.id } })
          .catch(() => {})  // quiet: notify() keeps its own failure
    }
  })
}
