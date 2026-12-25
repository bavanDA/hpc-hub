// The People window, kept outside the page: when sudo asks for your password the change runs in a Terminal tab, and
// back on Clusters the window opens again as it was, saying to finish there and Refresh (as Add a server's draft.ts).
import { useSyncExternalStore } from 'react'

import { call } from '../../../rpc'
import type { PeopleResult } from '../../../types/clusters'

export type Form = { name: string; user: string; userTyped: boolean; key: string; sudo: boolean }

export type PeopleWindow = {
  open: string  // the server's id, '' when closed
  adding: boolean  // the Add a person form instead of the list
  form: Form
  left: boolean  // a change went to the Terminal tab: Finish there, then Refresh
  added: { user: string; name: string } | null  // the person just added, for the line on what to tell them
  said: string  // the server's own line for the last change ("kpark added.")
  note: boolean  // that line has something to act on ("... they are still signed in")
}

const FORM: Form = { name: '', user: '', userTyped: false, key: '', sudo: false }
const CLOSED: PeopleWindow = { open: '', adding: false, form: FORM, left: false, added: null, said: '', note: false }

let state = CLOSED
const subs = new Set<() => void>()

export const getPeople = () => state

export function setPeople(change: Partial<PeopleWindow>) {
  state = { ...state, ...change }
  subs.forEach((fn) => fn())
}

export const setForm = (change: Partial<Form>) => setPeople({ form: { ...state.form, ...change } })

/** People in a server's menu: the list, empty of last time's notes. */
export const openPeople = (cluster: string) => setPeople({ ...CLOSED, open: cluster })

export const closePeople = () => setPeople(CLOSED)

export function usePeople(): PeopleWindow {
  return useSyncExternalStore((fn) => { subs.add(fn); return () => { subs.delete(fn) } }, () => state)
}

/** Not removed, as deleting their home folder is not safe (files of others, say): the window offers to remove them and keep the folder. */
export class KeepHome extends Error {}

const tabs = () => import('../../terminals/tabs')

/** One change on the server (people.add, people.lock, ...). Done over HPC Hub's ssh: answers the server's line to
 *  show, and whether it is a note. Sudo wants your password: the same change runs in a Terminal tab where you type it (HPC Hub never sees it),
 *  and the window waits to be refreshed; answers null. */
export async function change(method: string, params: Record<string, unknown>, go: (page: 'terminals') => void) {
  const r = await call<PeopleResult>(method, params)
  if ('needs_password' in r && r.needs_password) {
    (await tabs()).openCommand(r.title, r.argv)
    setPeople({ left: true, said: '', note: false })
    go('terminals')
    return null
  }
  if ('keep_home' in r) throw new KeepHome(r.text)
  return 'text' in r ? { said: r.text, note: !!r.note } : { said: '', note: false }
}
