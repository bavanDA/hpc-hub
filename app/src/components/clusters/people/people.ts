// People on a server you added: the accounts on it, who can use sudo, and a person added with their own key only.
// The server checks every value again (api/methods/people.py); these are the same checks as you type.
import { monthDay, t } from '../../../i18n'
import type { Cluster, Person, Session } from '../../../types/clusters'
import { agoText } from '../../chat/usageTimes'
import { isServer } from '../server'
import type { Form } from './store'

/** People is in a server's menu only while it is connected and your account there can use sudo. */
export const showPeople = (c: Pick<Cluster, 'kind'>, s: Pick<Session, 'state' | 'connected' | 'admin'>) =>
  isServer(c) && (s.connected ?? s.state === 'Connected') && !!s.admin

const USER = /^[a-z_][a-z0-9_-]{0,31}$/
// names a system or a package uses for itself: the backend's SYSTEM_NAMES in hpc_hub/core/people.py, copied
// (people.test.tsx checks the two are the same)
export const SYSTEM_NAMES = new Set([
  'root', 'daemon', 'bin', 'sys', 'sync', 'games', 'man', 'lp', 'mail', 'news', 'uucp', 'proxy', 'www-data', 'backup',
  'list', 'irc', 'gnats', 'nobody', 'nogroup', 'sshd', 'admin', 'sudo', 'wheel', 'adm', 'staff', 'users', 'operator',
  'halt', 'shutdown', 'ftp', 'postfix', 'dbus', 'messagebus', 'polkitd', 'syslog', '_apt', 'tss', 'uuidd', 'tcpdump',
  'landscape', 'pollinate', 'lxd', 'docker', 'chrony', 'ntp', 'rpc', 'rpcuser', 'nfsnobody', 'avahi', 'colord',
  'geoclue', 'pulse', 'rtkit', 'saned', 'usbmux', 'dnsmasq', 'mysql', 'postgres', 'redis', 'nginx', 'apache', 'http',
  'git', 'tty', 'disk', 'kmem', 'dialout', 'cdrom', 'floppy', 'tape', 'audio', 'video', 'plugdev', 'netdev', 'input',
  'render', 'kvm', 'shadow', 'utmp', 'ssl-cert', 'systemd', 'nvidia-persistenced', 'slurm', 'munge', 'ubuntu',
  'debian', 'fedora', 'centos', 'rocky', 'ec2-user', 'cloud-user', 'guest',
])

/** What is wrong with a user name as typed so far ('' when nothing, or when it is still empty). */
export function userProblem(user: string, taken: string[], server: string) {
  if (!user) return ''
  if (user.length > 32) return t('clusters.people.userLong')
  if (!USER.test(user)) return t('clusters.people.userBad')
  if (SYSTEM_NAMES.has(user) || user.startsWith('systemd-')) return t('clusters.people.userSystem', { user })
  if (taken.includes(user)) return t('clusters.people.userTaken', { user, name: server })
  return ''
}

/** A full name: plain text of at most 60 characters, without the : and , the passwd file uses, a backslash or =
 *  (the backend's person_name refuses the same). */
export function nameProblem(name: string) {
  const n = name.trim()
  // eslint-disable-next-line no-control-regex
  if (/[\x00-\x1f\x7f:,\\=]/.test(n)) return t('clusters.people.nameBad')
  if ([...n].length > 60) return t('clusters.people.nameLong')
  return ''
}

const KEY = /^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+={0,3}(?: .*)?$/

/** One public key line (my_key.py public_line: its spaces count as one): Join a server shows and copies only that. */
export const isKeyLine = (line: string) => {
  const k = line.trim()
  return !!k && k.length <= 16000 && !/[\n\r]/.test(k) && KEY.test(k.split(/\s+/).join(' '))
}

/** A public key is one line (my_key.py KEY_LINE); a private key pasted by mistake is said as that. */
export function keyProblem(key: string) {
  const k = key.trim()
  if (!k) return ''
  if (k.includes('PRIVATE KEY')) return t('clusters.people.keyPrivate')
  if (!isKeyLine(k)) return t('clusters.people.keyBad')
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

/** "Dec 1", with its year when that is not this one. */
function day(at: number) {
  const d = new Date(at * 1000)
  return d.getFullYear() === new Date().getFullYear() ? monthDay(d) : `${monthDay(d)}, ${d.getFullYear()}`
}

/** The Last sign-in column: You, when they were locked, "Signed in 2 h ago", Never, or what the server wrote. */
export function lastText(p: Person) {
  if (p.you) return t('clusters.people.you')
  if (p.locked && p.locked_at) return t('clusters.people.lockedOn', { date: day(p.locked_at) })
  if (p.last_at === 0) return t('clusters.people.never')
  if (!p.last_at) return p.last || t('clusters.people.lastUnknown')
  return Date.now() / 1000 - p.last_at < 30 * 86400 ? t('clusters.people.signedIn', { ago: agoText(p.last_at) })
    : t('clusters.people.signedInOn', { date: day(p.last_at) })
}

export type Tone = 'ok' | 'warn' | 'off'

/** The state pill: Locked first, then a person HPC Hub added without a key yet, else Active. */
export function personState(p: Pick<Person, 'locked' | 'key'>): [string, Tone] {
  if (p.locked) return [t('clusters.people.locked'), 'off']
  if (p.key === false) return [t('clusters.people.waiting'), 'warn']
  return [t('clusters.people.active'), 'ok']
}
