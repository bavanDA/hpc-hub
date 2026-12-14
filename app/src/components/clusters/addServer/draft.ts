// The Add a server form, kept outside the window: Open Terminal goes to the Terminals page to type the server's
// password, and back on Clusters the window opens again as it was, asking to Check once more.
import { useSyncExternalStore } from 'react'

import type { MyKey } from '../../../types/clusters'

export type Choice = 'default' | 'other' | 'new'

export type Draft = {
  open: boolean
  name: string
  host: string
  user: string
  port: string
  choice: Choice | null  // null: not picked yet, the first answer of servers.keys picks it
  other: string  // Another key's path as typed or chosen
  otherKey: MyKey | null  // that key once servers.use_key took it
  made: MyKey | null  // Make a new key's key, once made
  left: boolean  // went to the Terminal tab to put the key on the server
}

const EMPTY: Draft = { open: false, name: '', host: '', user: '', port: '22', choice: null, other: '', otherKey: null,
  made: null, left: false }

let draft = EMPTY
const subs = new Set<() => void>()

export const getDraft = () => draft

export function setDraft(change: Partial<Draft>) {
  draft = { ...draft, ...change }
  subs.forEach((fn) => fn())
}

/** Open the window; a form left half done comes back as it was. */
export const openDraft = () => setDraft({ open: true })

/** Cancel or Add server: the next window starts empty. */
export function clearDraft() {
  draft = EMPTY
  subs.forEach((fn) => fn())
}

export function useDraft(): Draft {
  return useSyncExternalStore((fn) => { subs.add(fn); return () => { subs.delete(fn) } }, () => draft)
}
