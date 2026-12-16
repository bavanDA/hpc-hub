// The Microsoft Store build (the cargo feature "store", src-tauri/src/lib.rs store_build; docs/microsoft-store.md):
// the Store installs every update, so the app never looks for one, never installs one and takes no quick fix. Settings
// and About say where updates come from instead, and Check for updates leaves the menu.
// In a plain browser (design work), ?store=1 pretends to be the Store build.
import { invoke } from '@tauri-apps/api/core'
import { useSyncExternalStore } from 'react'

import { noted } from '../report/recent'
import { inTauri } from './platform'

let store = !inTauri && new URLSearchParams(globalThis.location?.search).get('store') === '1'
const listeners = new Set<() => void>()

/** Whether this is the Store build, as far as known yet (false until the window has answered). */
export const storeBuild = () => store

/** Whether this is the Store build, once the window has answered. A window that can't answer is not one. */
export const storeReady: Promise<boolean> = !inTauri ? Promise.resolve(store)
  : Promise.resolve().then(() => invoke<boolean>('store_build')).then((on) => {
    store = on === true
    listeners.forEach((fn) => fn())
    return store
  }).catch(noted('Could not ask the window whether it is the Store build', false))

/** storeBuild() for a component: it draws again once the window has answered. */
export const useStoreBuild = () => useSyncExternalStore((fn) => {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}, storeBuild, storeBuild)

/** Tests only. */
export function pretendStore(on: boolean) { store = on; listeners.forEach((fn) => fn()) }
