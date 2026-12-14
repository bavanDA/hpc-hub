import { useSyncExternalStore } from 'react'

import { call, on } from '../../rpc'
import type { Cluster, Session } from '../../types/clusters'
import { inTauri } from '../app/platform'
import { noted } from '../report/recent'
import { rememberShort, shortName } from './loginCopy'

const MAX_LOG = 1000

type Snapshot = {
  clusters: Cluster[] | null
  sessions: Record<string, Session>
  logs: Record<string, string[]>
  error: string
  ready: boolean  // sessions are in: until then "not connected" would only flash
}

let snap: Snapshot = { clusters: null, sessions: {}, logs: {}, error: '', ready: false }
const subs = new Set<() => void>()

function set(change: Partial<Snapshot>) {
  snap = { ...snap, ...change }
  subs.forEach((fn) => fn())
}

function addLog(id: string, lines: string[], before = false) {
  const now = snap.logs[id] ?? []
  set({ logs: { ...snap.logs, [id]: (before ? [...lines, ...now] : [...now, ...lines]).slice(-MAX_LOG) } })
}

const clock = () => new Date().toLocaleTimeString('en-GB', { hour12: false })

const stop = [
  on('session', (d) => set({ sessions: { ...snap.sessions, [(d as Session).id]: d as Session } })),
  on('log', (d) => {
    const { id, line } = d as { id: string; line: string }
    addLog(id, [`${clock()}  ${line}`])
  }),
]
import.meta.hot?.dispose(() => stop.forEach((fn) => fn()))

function refreshSessions() {
  call<Session[]>('sessions.list')
    .then((all) => set({ sessions: Object.fromEntries(all.map((s) => [s.id, s])), ready: true }))
    .catch(() => set({ ready: true }))
}

let loaded = false

/** Load once; later calls do nothing (events keep it current). */
export function load() {
  if (loaded) return
  loaded = true
  call<Cluster[]>('clusters.list')
    .then((clusters) => {
      rememberShort(clusters)
      set({ clusters, error: '' })
      for (const c of clusters) {
        call<string[]>('clusters.log', { cluster: c.id }).then((lines) => addLog(c.id, lines, true))
          .catch(noted(`Could not read ${c.id}'s log`))
      }
    })
    .catch((e: Error) => { loaded = false; set({ error: e.message }) })
  refreshSessions()
  // a plain browser has no events: poll the demo data so the page still moves
  if (!inTauri) {
    setInterval(() => {
      refreshSessions()
      for (const c of snap.clusters ?? []) {
        call<string[]>('clusters.log', { cluster: c.id })
          .then((lines) => set({ logs: { ...snap.logs, [c.id]: lines } })).catch(noted(`Could not read ${c.id}'s log`))
      }
    }, 700)
  }
}

/** Put back a cluster the backend changed (clusters.update answers with it). */
/** The cluster's short name, for words on screen. */
export function clusterLabel(id: string): string {
  const c = snap.clusters?.find((x) => x.id === id)
  return c ? shortName(c) : id
}

export const isConnected = (id: string) => !!snap.sessions[id]?.connected

export function putCluster(c: Cluster) {
  set({ clusters: (snap.clusters ?? []).map((x) => (x.id === c.id ? c : x)) })
}

/** A server you just added (servers.add answers with it): on the page at once, with its log. */
export function addCluster(c: Cluster) {
  const list = snap.clusters ?? []
  set({ clusters: list.some((x) => x.id === c.id) ? list.map((x) => (x.id === c.id ? c : x)) : [...list, c] })
  rememberShort(snap.clusters ?? [])
}

/** A server you removed (servers.remove): gone from the page, its session and log too. */
export function dropCluster(id: string) {
  const sessions = { ...snap.sessions }
  const logs = { ...snap.logs }
  delete sessions[id]
  delete logs[id]
  set({ clusters: (snap.clusters ?? []).filter((x) => x.id !== id), sessions, logs })
}

/** Hear every change, outside React (the kept tabs watch the clusters' nodes: terminals/workspace/watch.ts). */
export function watchClusters(fn: (s: Snapshot) => void): () => void {
  const each = () => fn(snap)
  subs.add(each)
  return () => { subs.delete(each) }
}

export const clusterSnapshot = () => snap

export function useClusters(): Snapshot {
  return useSyncExternalStore((fn) => { subs.add(fn); return () => subs.delete(fn) }, () => snap)
}
