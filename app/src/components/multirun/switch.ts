// Run on several clusters is experimental: nothing of it shows until its switch in Settings is on.
import { useSyncExternalStore } from 'react'

let on = false
const heard = new Set<() => void>()
export const setSeveral = (yes: boolean) => { if (yes === on) return; on = yes; heard.forEach((f) => f()) }
export const useSeveral = () => useSyncExternalStore((f) => { heard.add(f); return () => heard.delete(f) }, () => on)
