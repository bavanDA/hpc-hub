// People on the demo Lab server. Adding a person answers as when sudo wants your password: a Terminal tab, and the
// person is on the list 8 seconds later, as if you typed it there (?sudonopw: done over HPC Hub's ssh). Every
// other change is done at once. ab12 is signed in, mlee waits for their key, sl33 is locked; kpark is free to add.
import type { People, PeopleResult, Person } from '../types/clusters'
import { demoCluster } from './clusters'

const q = new URLSearchParams(typeof location === 'undefined' ? '' : location.search)
const person = (user: string, name: string, uid: number, more: Partial<Person> = {}): Person =>
  ({ user, name, uid, home: `/home/${user}`, sudo: false, locked: false, key: true, last: '', you: false, ...more })

const seconds = Date.now() / 1000
const lists: Record<string, Person[]> = {}
const listOf = (cluster: string) => (lists[cluster] ??= [
  person('jdoe', 'Jane Doe', 1000, { sudo: true, key: null, you: true, last_at: seconds - 1800 }),
  person('ab12', 'Alex Brown', 1001, { sudo: true, last_at: seconds - 2 * 3600 }),
  person('mlee', 'Min Lee', 1004, { key: false, last_at: 0 }),
  person('sl33', 'Sam Lee', 1002, { locked: true, last_at: seconds - 40 * 86400, locked_at: seconds - 24 * 86400 }),
])

let typing: { cluster: string; at: number; person: Person } | null = null  // an add still in the Terminal tab

/** The list as the server has it now: the person added in the Terminal tab once the password was typed. */
function now(cluster: string) {
  if (typing && typing.cluster === cluster && Date.now() >= typing.at) {
    listOf(cluster).push(typing.person)
    typing = null
  }
  return listOf(cluster)
}

const slow = <T>(value: () => T, ms = 700) =>
  new Promise<T>((done, fail) => setTimeout(() => { try { done(value()) } catch (e) { fail(e) } }, ms))

function who(cluster: string, user: string) {
  const p = listOf(cluster).find((x) => x.user === user)
  if (!p) throw new Error(`There is no account ${user} on this server.`)
  if (p.you) throw new Error("That is your own account: HPC Hub doesn't change it.")
  return p
}

const done = (text: string): PeopleResult => ({ done: true, text })

type Add = { cluster: string; user: string; name: string; key: string; sudo: boolean }

function add({ cluster, user, name, key, sudo }: Add): PeopleResult {
  const list = now(cluster)
  if (list.some((p) => p.user === user)) throw new Error(`${user} is already on this server.`)
  const added = person(user, name, 1000 + list.length, { sudo, key: !!key, last_at: 0 })
  if (q.has('sudonopw')) { list.push(added); return done(`${user} added.`) }
  typing = { cluster, at: Date.now() + 8000, person: added }
  const host = demoCluster(cluster)?.host ?? 'lab.example.edu'
  return { needs_password: true, title: `Add ${user}`,
    argv: ['ssh', '-t', '-p', '22', `jdoe@${host}`, '--', 'sudo', 'sh', '-c', `useradd -m -s /bin/bash ${user}`] }
}

export const answers = {
  'people.list': ({ cluster }: { cluster: string }) => slow((): People => ({ you: 'jdoe', admin: true, group: 'sudo',
    people: structuredClone(now(cluster)) }), 500),
  'people.add': (p: Add) => slow(() => add(p)),
  'people.add_key': ({ cluster, user }: { cluster: string; user: string; key: string }) => slow(() => {
    who(cluster, user).key = true
    return done(`Key added for ${user}.`)
  }),
  'people.set_sudo': ({ cluster, user, on }: { cluster: string; user: string; on: boolean }) => slow(() => {
    who(cluster, user).sudo = on
    return done(on ? `${user} can use sudo.` : `${user} can't use sudo any more.`)
  }),
  'people.lock': ({ cluster, user }: { cluster: string; user: string }) => slow(() => {
    Object.assign(who(cluster, user), { locked: true, locked_at: Date.now() / 1000 })
    // ab12 is signed in now: locked, with a note
    return user === 'ab12' ? { done: true, note: true, text: `${user} can't sign in any more. They are signed in now `
      + 'or have a program running, and that goes on until it ends.' } : done(`${user} is locked. Their files stay.`)
  }),
  'people.unlock': ({ cluster, user }: { cluster: string; user: string }) => slow(() => {
    who(cluster, user).locked = false
    return done(`${user} unlocked.`)
  }),
  'people.remove': ({ cluster, user, home }: { cluster: string; user: string; home: boolean }) => slow(() => {
    who(cluster, user)
    lists[cluster] = listOf(cluster).filter((p) => p.user !== user)
    return done(home ? `${user} removed with their home folder.` : `${user} removed. Their home folder stays.`)
  }),
}
