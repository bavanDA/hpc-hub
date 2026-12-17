import { call } from '../../rpc'
import { noted } from '../report/recent'
import { inTauri, inWebDemo } from './platform'
import type { Profiles } from './types'

let profiles: Promise<Profiles> | null = null
type Ask = (url: string, found: Profiles) => void
let ask: Ask | null = null

/** The picker's way in (LinkPicker); without one, links open in your default. */
export const setAsk = (fn: Ask | null) => { ask = fn }

let known: Profiles | null = null

/** The Chrome profiles and the default; Preferences calls forgetProfiles() after a change. None unless
 *  Settings > Advanced > Links > "Choose a Chrome profile for links" is on: then the backend doesn't look at Chrome.
 *  A list is kept once found; none, or a call that failed, is asked again next time: kept, one miss (the backend
 *  busy at start, Chrome's file read while Chrome rewrote it) meant no picker and a greyed-out default until HPC Hub
 *  restarted (2026-12-16 owner: "it used to ask which browser ... the default doesn't work"). */
export function getProfiles(): Promise<Profiles> {
  if (profiles) return profiles
  const asked: Promise<Profiles> = call<Profiles>('browser.profiles')
    .catch(() => ({ profiles: [], default: '' }))  // quiet: rpc.ts keeps the failed call; asked again next time
    .then((p) => {
      known = p
      if (!p.profiles.length && profiles === asked) profiles = null
      return p
    })
  profiles = asked
  return asked
}
const PROFILES_KEY = 'hpchub-profiles-changed'
let rev = 0

export const forgetProfiles = () => {
  profiles = null
  known = null
  if (typeof window === 'undefined' || typeof localStorage === 'undefined') return
  try {
    localStorage.setItem(PROFILES_KEY, `${Date.now()}-${++rev}`)
  } catch {  // quiet: storage blocked; only another window already open misses the notice
  }
}

/** This window drops its cached Chrome profiles when Settings changes them in another window (a tab's own window
 *  has no Settings). Answers how to stop. */
export function followProfiles(): () => void {
  const on = (e: StorageEvent) => {
    if (e.key === PROFILES_KEY) { profiles = null; known = null }
  }
  window.addEventListener('storage', on)
  return () => window.removeEventListener('storage', on)
}

/** Whether links may open in another Chrome profile (the switch is on and Chrome has some), as last read: a
 *  right-click menu, which can't wait, offers "Open in another Chrome profile" only then. */
export const chromeProfilesListed = () => !!known?.profiles.length

/** Right-click > Open in another Chrome profile: the picker, whichever is the default; the system browser when
 *  there is nothing to pick. */
export async function pickProfile(url: string): Promise<void> {
  const found = await getProfiles()
  if (found.profiles.length && ask) ask(url, found)
  else await openSystem(url)
}

let demoSays: ((url: string) => void) | null = null
/** The website's demo opens no link (its addresses are made up: a VS Code tunnel, a sign-in page): it says so, in a
 *  toast (ToastProvider). */
export const setDemoLinkNote = (fn: ((url: string) => void) | null) => { demoSays = fn }

/** In the system browser, in front of HPC Hub: open_url (src-tauri/src/links.rs) hands the browser the window's
 *  focus token, which Wayland needs (2026-12-02, owner: "the tab will be open in background"); the opener if that
 *  command isn't there (an older window). */
export async function openSystem(url: string): Promise<void> {
  if (inWebDemo) { demoSays?.(url); return }
  if (!inTauri) { window.open(url, '_blank', 'noopener'); return }
  try {
    const { invoke } = await import('@tauri-apps/api/core')
    await invoke('open_url', { url })
  } catch (e) {
    noted("Could not open the link the window's way, so with the opener")(e)
    const { openUrl } = await import('@tauri-apps/plugin-opener')
    await openUrl(url)
  }
}

/** In that Chrome profile ("" is the system browser), or the system browser when Chrome can't. */
export async function openIn(url: string, profile: string): Promise<void> {
  if (profile && await call<boolean>('browser.open', { url, profile })
    .catch(() => false)) return  // quiet: rpc.ts keeps it; the system browser opens it
  await openSystem(url)
}

export async function openLink(url: string): Promise<void> {
  const found = await getProfiles()
  if (!found.profiles.length) return openSystem(url)
  if (ask) ask(url, found)
  else await openIn(url, found.default)
}
