import { t } from '../../i18n'
import { on } from '../../rpc'
import type { Transfer } from '../../types/projects'

let copies: Transfer[] = []
const listeners = new Set<() => void>()

export function setCopies(next: Transfer[]) {
  copies = next
  listeners.forEach((fn) => fn())
}

// A done copy can still get a note (the links Globus left out) some seconds later: it doesn't bring a cleared one back.
const cleared = new Set<string>()

/** Take a finished copy off the list, for good. */
export function clearCopy(id: string) {
  cleared.add(id)
  setCopies(copies.filter((x) => x.id !== id))
}

on('transfer', (d) => {
  const got = d as Transfer
  if (!got.id.startsWith('project-')) return  // the Files page shows its own
  if (cleared.has(got.id)) return
  setCopies(copies.some((x) => x.id === got.id) ? copies.map((x) => x.id === got.id ? got : x) : [got, ...copies])
})

/** Show a copy before its first event arrives. */
export function expectCopies(ids: string[], title: string) {
  setCopies([...ids.filter((id) => !copies.some((x) => x.id === id)).map((id) => ({
    id, title, done: 0, total: 0, status: t('backend.projects.starting'), finished: false, error: '' })), ...copies])
}

export const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn) } }

export const getCopies = () => copies
