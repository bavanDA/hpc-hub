// The folder of a chat's session from the cluster's list of sessions, for the folder link in the chat's title while
// the chat itself hasn't said it: its tab shows the terminal, or came back with HPC Hub (2026-12-13 report: the
// link was missing and the files couldn't be opened from there).
import { useEffect, useState } from 'react'

import { call } from '../../rpc'
import type { Listing } from '../../types/terminals'
import type { Tab } from '../terminals/tabs'

export const sessionPath = (listing: Listing | null, session: string) =>
  listing?.sessions.find((s) => s.name === session)?.path ?? ''

/** known: the folder the chat said; asked only while there is none, once for each session and node. */
export function useSessionPath(tab: Pick<Tab, 'cluster' | 'session' | 'node'>, known: string): string {
  const [path, setPath] = useState('')
  const asks = !known && !!tab.session && !!tab.cluster
  useEffect(() => {
    if (!asks) return
    let gone = false
    call<Listing>('terminals.list', { cluster: tab.cluster, node: tab.node })
      .then((listing) => { if (!gone) setPath(sessionPath(listing, tab.session)) })
      .catch(() => {})  // quiet: rpc.ts keeps the failed call; the title shows no folder then
    return () => { gone = true }
  }, [asks, tab.cluster, tab.session, tab.node])
  return known || path
}
