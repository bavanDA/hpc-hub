// The kept tabs of each cluster as the app knows them, and the bring-back runs going on: one store, read by the tabs,
// the Sessions list, the bar under a terminal, the cluster card and the Get a node window.
import { useSyncExternalStore } from 'react'

import { call } from '../../../rpc'
import type { KeptTab, Workspace } from './types'

/** A bring-back on its way: wait (for the node), node (bringing them back one by one), done. */
export type Run = {
  cluster: string
  picks: { session: string; message: string; here?: boolean }[]  // here: it ran on the server itself or the login
                                                                 // node, so there is no node to wait for
  from: string  // the dead job they ran in
  phase: 'wait' | 'node' | 'done'
  node: string
  job: string  // the request in the queue, once known
  since: number  // ms, when Get node was pressed
  doing: string  // the session coming back now
  done: string[]
  failed: string[]
  unsent?: boolean  // a message was kept back: the chat it was for was never saved
}

type State = {
  spaces: Record<string, Workspace>
  runs: Record<string, Run>
  elsewhere: Record<string, boolean>  // tabs opened here from what another computer kept
}

let state: State = { spaces: {}, runs: {}, elsewhere: {} }
const subs = new Set<() => void>()

export const getStore = () => state

export function setStore(change: Partial<State>) {
  state = { ...state, ...change }
  subs.forEach((fn) => fn())
}

export function subscribe(fn: () => void) {
  subs.add(fn)
  return () => { subs.delete(fn) }
}

export function useStore(): State {
  return useSyncExternalStore(subscribe, getStore)
}

export function putSpace(cluster: string, w: Workspace) {
  setStore({ spaces: { ...state.spaces, [cluster]: w } })
}

export function putRun(cluster: string, run: Run | null) {
  const runs = { ...state.runs }
  if (run) runs[cluster] = { ...run }
  else delete runs[cluster]
  setStore({ runs })
}

export const keptTab = (spaces: State['spaces'], cluster: string, session: string): KeptTab | undefined =>
  spaces[cluster]?.tabs.find((x) => x.session === session)

/** Read the cluster's kept tabs again (each looked at: live, ended or gone). */
export async function readSpace(cluster: string): Promise<Workspace> {
  const w = await call<Workspace>('workspace.read', { cluster })
  putSpace(cluster, w)
  return w
}

/** For tests: back to nothing. */
export function resetStore() {
  state = { spaces: {}, runs: {}, elsewhere: {} }
}
