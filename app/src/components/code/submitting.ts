import { useSyncExternalStore } from 'react'

type Script = { cluster: string; path: string }

// scripts whose submit has no answer yet: kept here, not on the page, so going to another page and back doesn't forget it
const going = new Set<string>()
const subscribers = new Set<() => void>()
const key = (s: Script) => `${s.cluster}\n${s.path}`

/** Runs work, the submit of that script; while one of the same script goes on it does nothing. */
export async function submitOnce(script: Script, work: () => Promise<void>): Promise<void> {
  const k = key(script)
  if (going.has(k)) return
  const change = (how: 'add' | 'delete') => { going[how](k); subscribers.forEach((fn) => fn()) }
  change('add')
  try { await work() } finally { change('delete') }
}

export const isSubmitting = (script: Script) => going.has(key(script))

export function useSubmitting(script: Script): boolean {
  return useSyncExternalStore((fn) => { subscribers.add(fn); return () => subscribers.delete(fn) }, () => isSubmitting(script))
}
