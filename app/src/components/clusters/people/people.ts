// People on a server you added: the accounts on it, who can use sudo, and a person added with their own key only.
// The server checks every value again (api/methods/people.py); these are the same checks as you type.
import { t } from '../../../i18n'
import type { Cluster, Person, Session } from '../../../types/clusters'
import { isServer } from '../server'
import type { Form } from './store'

/** People is in a server's menu only while it is connected and your account there can use sudo. */
export const showPeople = (c: Pick<Cluster, 'kind'>, s: Pick<Session, 'state' | 'connected' | 'admin'>) =>
  isServer(c) && (s.connected ?? s.state === 'Connected') && !!s.admin

const USER = /^[a-z_][a-z0-9_-]{0,31}$/
// names a Linux system keeps for itself (the backend's list too)
const SYSTEM = new Set(['root', 'daemon', 'bin', 'sys', 'sync', 'games', 'man', 'lp', 'mail', 'news', 'uucp', 'proxy',
  'www-data', 'backup', 'list', 'irc', 'gnats', 'nobody', 'nogroup', 'sshd', 'admin', 'sudo', 'wheel', 'adm', 'staff',
  'users', 'operator', 'halt', 'shutdown', 'ftp', 'messagebus', 'syslog', 'polkitd', 'dbus', 'docker', '_apt'])

/** What is wrong with a user name as typed so far ('' when nothing, or when it is still empty). */
export function userProblem(user: string, taken: string[], server: string) {
  if (!user) return ''
  if (user.length > 32) return t('clusters.people.userLong')
  if (!USER.test(user)) return t('clusters.people.userBad')
  if (SYSTEM.has(user) || user.startsWith('systemd-')) return t('clusters.people.userSystem', { user })
  if (taken.includes(user)) return t('clusters.people.userTaken', { user, name: server })
  return ''
}

/** A full name: plain text of at most 60 characters, without the : and , the passwd file uses. */
export function nameProblem(name: string) {
  if (/[:,]/.test(name) || /\p{Cc}/u.test(name)) return t('clusters.people.nameBad')
  if (name.trim().length > 60) return t('clusters.people.nameLong')
  return ''
}

const KEY = /^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+={0,3}(?: .*)?$/

/** A public key is one line (servers.py KEY_LINE); a private key pasted by mistake is said as that. */
export function keyProblem(key: string) {
  const k = key.trim()
  if (!k) return ''
  if (k.includes('PRIVATE KEY')) return t('clusters.people.keyPrivate')
  if (k.includes('\n') || !KEY.test(k)) return t('clusters.people.keyBad')
  return ''
}

/** What the form says is wrong, field by field ('' when nothing), and whether Add person can go. */
export function formCheck(f: Form, taken: string[], server: string) {
  const user = f.user.trim()
  const problems = { name: nameProblem(f.name), user: userProblem(user, taken, server), key: keyProblem(f.key) }
  const ready = !!f.name.trim() && !!user && !problems.name && !problems.user && !problems.key
  return { problems, ready }
}

/** "kpark" for "Kim Park": the first letter and the last name, as a start the user name box can show. */
export function suggestUser(name: string) {
  const parts = name.toLowerCase().normalize('NFD').replace(/[^a-z\s]/g, '').split(/\s+/).filter(Boolean)
  if (!parts.length) return ''
  const user = parts.length > 1 ? parts[0][0] + parts[parts.length - 1] : parts[0]
  return user.slice(0, 32)
}

/** "Kim" for Kim Park; the user name when there is no name. */
export const firstName = (p: Pick<Person, 'name' | 'user'>) => p.name.trim().split(/\s+/)[0] || p.user

export type Tone = 'ok' | 'warn' | 'off'

/** The state pill: Locked first, then a person HPC Hub added without a key yet, else Active. */
export function personState(p: Pick<Person, 'locked' | 'key'>): [string, Tone] {
  if (p.locked) return [t('clusters.people.locked'), 'off']
  if (p.key === false) return [t('clusters.people.waiting'), 'warn']
  return [t('clusters.people.active'), 'ok']
}
