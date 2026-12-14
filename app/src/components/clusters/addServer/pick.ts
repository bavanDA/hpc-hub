// Which key the Add a server window uses, and when Add server may be pressed: only after a Check that signed in
// with exactly what the form says now.
import type { MyKey, ServerKeys } from '../../../types/clusters'
import { parseAddress } from '../server'
import type { Choice, Draft } from './draft'

/** ~/.ssh/id_ed25519 for /home/jdoe/.ssh/id_ed25519 (and the same on macOS and Windows). */
export const home = (path: string) => path.replace(/^(\/home\/[^/]+|\/Users\/[^/]+|[A-Za-z]:\\Users\\[^\\]+)(?=[/\\])/, '~')

/** The first pick: your default key when ~/.ssh has one, else a new key. */
export const firstChoice = (keys: ServerKeys): Choice => (keys.default ? 'default' : 'new')

type Picked = Pick<Draft, 'choice' | 'other' | 'otherKey' | 'made'>

/** The key picked, once there is one to sign in with (Another key: once servers.use_key took the typed path). */
export function chosenKey(d: Picked, keys: ServerKeys | null): MyKey | null {
  if (d.choice === 'default') return keys?.default ?? null
  if (d.choice === 'other') return d.otherKey && d.otherKey.path === d.other.trim() ? d.otherKey : null
  if (d.choice === 'new') return d.made
  return null
}

/** What a Check is for: the address, port, user and key. A Check counts only while this stays the same. */
export function checkedFor(d: Pick<Draft, 'host' | 'port' | 'user'>, key: MyKey | null) {
  return JSON.stringify([d.host.trim(), d.port.trim() || '22', d.user.trim(), key?.path ?? ''])
}

/** Add server is on only after a Check that signed in, for what the form says now. */
export function addReady(check: { ok: boolean; for: string } | null, now: string) {
  return !!check?.ok && check.for === now
}

/** The port typed, or 22; null when it isn't a port. */
export function portOf(text: string): number | null {
  const s = text.trim() || '22'
  if (!/^\d{1,5}$/.test(s)) return null
  const n = Number(s)
  return n >= 1 && n <= 65535 ? n : null
}

/** What a pasted address fills in ("jdoe@lab.example.edu:2222": the user name and port too); null for a plain host,
 *  which the field takes as typed. */
export function addressFields(text: string): Partial<Pick<Draft, 'host' | 'user' | 'port'>> | null {
  const a = parseAddress(text)
  if (!a.user && !a.port) return null
  return { host: a.host, ...(a.user ? { user: a.user } : {}), ...(a.port ? { port: String(a.port) } : {}) }
}
