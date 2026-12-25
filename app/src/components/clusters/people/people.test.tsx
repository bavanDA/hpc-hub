// People on your server: the checks as you type, the People entry only where your account can use sudo, giving
// sudo asks first, your own row can't be changed, and a change that needs your sudo password opens a Terminal tab.
import { renderToStaticMarkup } from 'react-dom/server'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { en } from '../../../i18n'
import type { Cluster, Person, Session } from '../../../types/clusters'
import backend from '../../../../../hpc_hub/core/people.py?raw'
import card from '../../ClusterCard.tsx?raw'
import dialog from './PeopleDialog.tsx?raw'
import { AddPerson } from './AddPerson'
import { firstName, formCheck, isKeyLine, keyProblem, lastText, nameProblem, personState, showPeople, suggestUser, SYSTEM_NAMES,
  userProblem } from './people'
import { PeopleTable } from './PeopleTable'
import { RemoveDialog, RemoveHome } from './RemoveDialog'
import { SudoDialog } from './PeopleDialog'
import { change, getPeople, KeepHome, openPeople, type Form } from './store'

const calls: [string, Record<string, unknown>][] = []
let answer: unknown = null
const opened: [string, string[]][] = []

vi.mock('../../../rpc', () => ({
  call: (method: string, params: Record<string, unknown>) => { calls.push([method, params]); return Promise.resolve(answer) },
}))
vi.mock('../../terminals/tabs', () => ({
  openCommand: (title: string, argv: string[]) => { opened.push([title, argv]); return 'log/1' },
}))
vi.mock('../../ui/OnTop', () => ({ OnTop: ({ children }: { children: ReactNode }) => children }))
vi.mock('../../../nav', () => ({ useGo: () => () => {} }))

const P = en.clusters.people
const html = (node: ReactNode) => renderToStaticMarkup(node).replaceAll('&#x27;', "'")
const person = (user: string, more: Partial<Person> = {}): Person =>
  ({ user, name: '', uid: 1001, sudo: false, locked: false, key: true, last: '', you: false, ...more })
const PEOPLE = [person('jdoe', { name: 'Jane Doe', sudo: true, you: true }), person('ab12', { name: 'Alex Brown' }),
  person('sl33', { name: 'Sam Lee', locked: true })]

describe('the user name, checked as you type', () => {
  const check = (user: string) => userProblem(user, ['jdoe', 'ab12'], 'Lab server')
  it('says nothing while empty or fine', () => {
    expect(check('')).toBe('')
    expect(check('kpark')).toBe('')
    expect(check('k_park-2')).toBe('')
  })
  it('wants lowercase letters, digits, _ and -, from a letter', () => {
    for (const bad of ['Kpark', 'k park', '2kpark', '-kpark', 'kpark!', 'kpárk']) expect(check(bad)).toBe(P.userBad)
  })
  it('has at most 32 characters', () => expect(check('k'.repeat(33))).toBe(P.userLong))
  it("is never a name the system uses, or one that's there", () => {
    expect(check('root')).toBe(P.userSystem.replace('{user}', 'root'))
    expect(check('sudo')).toBe(P.userSystem.replace('{user}', 'sudo'))
    expect(check('ab12')).toBe(P.userTaken.replace('{user}', 'ab12').replace('{name}', 'Lab server'))
  })
  it("refuses the backend's system names, the same list", () => {
    const block = backend.slice(backend.indexOf('SYSTEM_NAMES = frozenset({'))
    const python = [...block.slice(0, block.indexOf('})')).matchAll(/"([^"]+)"/g)].map((m) => m[1])
    expect(python.length).toBeGreaterThan(80)
    expect([...SYSTEM_NAMES].sort()).toEqual([...python].sort())
    for (const name of ['postgres', 'slurm', 'ubuntu', 'systemd-network']) expect(check(name)).toBe(P.userSystem.replace('{user}', name))
  })
  it('follows the name until you type one', () => {
    expect(suggestUser('Kim Park')).toBe('kpark')
    expect(suggestUser('Sam')).toBe('sam')
    expect(suggestUser('')).toBe('')
  })
  it('shows its problem under the box, and Add person waits for a fine one', () => {
    const form = (f: Partial<Form>): Form => ({ name: 'Kim Park', user: 'kpark', userTyped: true, key: '', sudo: false, ...f })
    const out = html(<AddPerson form={form({ user: 'Kpark' })} taken={[]} server="Lab server" onChange={() => {}}
      onSubmit={() => {}} />)
    expect(out).toContain(P.userBad)
    expect(formCheck(form({ user: 'Kpark' }), [], 'Lab server').ready).toBe(false)
    expect(formCheck(form({ user: 'kpark' }), [], 'Lab server').ready).toBe(true)
    expect(formCheck(form({ name: '' }), [], 'Lab server').ready).toBe(false)
    expect(formCheck(form({ key: 'not a key' }), [], 'Lab server').ready).toBe(false)
  })
})

describe('their name', () => {
  it('refuses what the backend refuses: : , \\ = and control characters', () => {
    expect(nameProblem('Kim Park')).toBe('')
    expect(nameProblem("Kim O'Park")).toBe('')
    for (const bad of ['Kim:Park', 'Park, Kim', 'a\\b', 'a=b', 'Kim\x07', 'Kim\nPark']) expect(nameProblem(bad)).toBe(P.nameBad)
    expect(P.nameBad).toMatch(/backslash or =/)
    expect(nameProblem('K'.repeat(61))).toBe(P.nameLong)
    expect(nameProblem(' ' + 'K'.repeat(60) + ' ')).toBe('')
  })
})

describe('their key', () => {
  it('is one public key line, or nothing yet', () => {
    expect(keyProblem('')).toBe('')
    expect(keyProblem('ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleOnly kpark@laptop')).toBe('')
    expect(keyProblem('ssh-ed25519')).toBe(P.keyBad)
    expect(keyProblem('ssh-ed25519 AAAA\nssh-rsa BBBB')).toBe(P.keyBad)
    expect(keyProblem('-----BEGIN OPENSSH PRIVATE KEY-----\nb3Blbn\n-----END OPENSSH PRIVATE KEY-----')).toBe(P.keyPrivate)
    expect(isKeyLine('ssh-ed25519  AAAAC3 kpark@laptop')).toBe(true)  // spaces count as one, as on the backend
    expect(isKeyLine('ssh-ed25519 AAAAC3 kpark@laptop\r\nssh-rsa BBBB')).toBe(false)
  })
})

describe('People in the menu', () => {
  const server = { kind: 'server' } as Pick<Cluster, 'kind'>
  const on = (s: Partial<Session>) => ({ state: 'Connected', connected: true, ...s }) as Session
  it('only on a connected server where your account can use sudo', () => {
    expect(showPeople(server, on({ admin: true }))).toBe(true)
    expect(showPeople(server, on({ admin: false }))).toBe(false)
    expect(showPeople(server, on({}))).toBe(false)  // an older backend says nothing: no People
    expect(showPeople(server, on({ admin: true, state: 'Disconnected', connected: false }))).toBe(false)
    expect(showPeople({ kind: undefined } as Pick<Cluster, 'kind'>, on({ admin: true }))).toBe(false)  // a cluster
  })
  it('is first in the card menu by that rule, and Remove server is last, after Disconnect', () => {
    const menu = card.slice(card.indexOf('const more'), card.indexOf('const agents'))
    const at = ["t('clusters.people.menu')", "t('clusters.card.disconnect')", "t('clusters.server.remove')"]
      .map((w) => menu.indexOf(w))
    expect(at).toEqual([...at].sort((a, b) => a - b))
    expect(card).toContain("...(showPeople(c, s) ? [[{ label: t('clusters.people.menu'), icon: UserCog, onClick: () => openPeople(c.id) }]] : [])")
  })
})

describe('the list', () => {
  const table = (admin = true) => html(<PeopleTable people={PEOPLE} admin={admin} busy=""
    onSudo={() => {}} onLock={() => {}} onRemove={() => {}} />)
  const rows = (out: string) => out.split('<tr').slice(2)  // the head row first

  it("can't change your own row: its sudo box is off and it has no buttons", () => {
    const [you, other] = rows(table())
    expect(you).toContain('You')
    expect(you.match(/disabled=""/g)).toHaveLength(1)
    expect(you).toContain(`title="${P.notYou}"`)
    expect(you).not.toContain('<button')
    expect(other.match(/<button/g)).toHaveLength(2)
    expect(other).not.toContain('disabled=""')
  })
  it('says each state: Active, Locked, Waiting for their key', () => {
    expect(personState(person('ab12'))[0]).toBe(P.active)
    expect(personState(person('sl33', { locked: true, key: false }))[0]).toBe(P.locked)
    expect(personState(person('kpark', { key: false }))[0]).toBe(P.waiting)
    expect(personState(person('kpark', { key: null }))[0]).toBe(P.active)  // not made by HPC Hub: not known
    expect(rows(table())[2]).toContain(P.unlock)
  })
  it('changes nothing when your account there can not use sudo', () => {
    expect(rows(table(false)).map((row) => row.match(/disabled=""/g)?.length)).toEqual([1, 3, 3])
  })
  it('says when they last signed in, or when they were locked', () => {
    const now = Date.now() / 1000
    const dec1 = new Date(new Date().getFullYear(), 11, 1, 12).getTime() / 1000
    const last = (more: Partial<Person>) => lastText(person('ab12', more))
    expect(last({ last_at: now - 2 * 3600 - 5 })).toBe('Signed in 2 h ago')
    expect(last({ last_at: now - 400 * 86400 })).toMatch(/^Signed in on [A-Z][a-z]{2} \d+, 20\d\d$/)
    expect(last({ last_at: 0, last: 'Never logged in' })).toBe(P.never)
    expect(last({ locked: true, last_at: now, locked_at: dec1 })).toBe('Locked on Dec 1')
    expect(last({ locked: true, last_at: 0 })).toBe(P.never)  // locked by an older HPC Hub: the day isn't known
    expect(last({ last_at: null, last: 'Dec 13 09:30' })).toBe('Dec 13 09:30')
    expect(last({})).toBe(P.lastUnknown)
    expect(last({ you: true, last_at: now })).toBe(P.you)
  })
  it('has Add key under the rows, in the same box', () => {
    const out = html(<PeopleTable people={PEOPLE} admin busy="" onSudo={() => {}} onLock={() => {}}
      onRemove={() => {}}><p>key form</p></PeopleTable>)
    expect(out).toMatch(/<\/table><\/div><p>key form<\/p><\/div>$/)
  })
  it('the name for a line to tell them', () => {
    expect(firstName({ name: 'Kim Park', user: 'kpark' })).toBe('Kim')
    expect(firstName({ name: '', user: 'kpark' })).toBe('kpark')
  })
})

describe('sudo', () => {
  it('asks first before giving it; taking it away runs at once', () => {
    expect(dialog).toContain("onSudo={(p, on) => (on ? setAsk({ sudo: p }) : run(p.user, 'people.set_sudo', { user: p.user, on }))}")
    expect(dialog).toContain("onGive={() => run(ask.sudo.user, 'people.set_sudo', { user: ask.sudo.user, on: true })}")
  })
  it('the question says they can change anything and read every file', () => {
    const out = html(<SudoDialog person={person('ab12')} onGive={() => {}} onClose={() => {}} />)
    expect(out).toContain(P.sudoTitle.replace('{user}', 'ab12'))
    expect(out).toContain(P.sudoText)
    expect(P.sudoText).toMatch(/change anything.*read every file/)
  })
  it('is off in Add a person until you check it, with the same warning', () => {
    const out = html(<AddPerson form={{ name: '', user: '', userTyped: false, key: '', sudo: false }} taken={[]}
      server="Lab server" onChange={() => {}} onSubmit={() => {}} />)
    expect(out).toMatch(/<input type="checkbox"(?![^>]*checked)[^>]*>/)
    expect(out).toContain(P.sudoText)
    openPeople('srv-lab-server')
    expect(getPeople().form.sudo).toBe(false)
  })
})

describe('Remove', () => {
  it('asks, and keeps their home folder unless you check the box', () => {
    const out = html(<RemoveDialog person={person('sl33', { home: '/home/sl33' })} onRemove={() => {}} onClose={() => {}} />)
    expect(out).toContain(P.removeTitle.replace('{user}', 'sl33'))
    expect(out).toContain(P.removeHome)
    expect(out).toMatch(/<input type="checkbox"(?![^>]*checked)[^>]*>/)
    expect(out).not.toContain('/home/sl33')
  })
  it('says which folder goes when the box is checked', () => {
    const p = person('kpark', { home: '/home/kpark' })
    expect(html(<RemoveHome person={p} home onChange={() => {}} />))
      .toContain(P.removeHomeFolder.replace('{home}', '/home/kpark'))
    expect(html(<RemoveHome person={p} home={false} onChange={() => {}} />)).not.toContain('/home/kpark')
    expect(html(<RemoveHome person={person('kpark')} home onChange={() => {}} />)).not.toContain(
      P.removeHomeFolder.replace(' {home}', ''))  // an older backend: no folder to say
  })
})

describe('a change that needs your sudo password', () => {
  beforeEach(() => { calls.length = 0; opened.length = 0; openPeople('srv-lab-server') })

  it('opens the Terminal tab with the command and says to finish there', async () => {
    const argv = ['ssh', '-t', 'jdoe@lab.example.edu', '--', 'sudo', 'sh', '-c', 'useradd kpark']
    answer = { needs_password: true, argv, title: 'Add kpark' }
    const pages: string[] = []
    const said = await change('people.add', { cluster: 'srv-lab-server', user: 'kpark' }, (p) => pages.push(p))
    expect(said).toBeNull()
    expect(opened).toEqual([['Add kpark', argv]])
    expect(pages).toEqual(['terminals'])
    expect(getPeople().left).toBe(true)
    expect(getPeople().open).toBe('srv-lab-server')  // the window comes back on Clusters
    expect(P.terminal).toBe('Finish in the Terminal tab, then Refresh.')
  })
  it('done over ssh: the server line, no Terminal tab', async () => {
    answer = { done: true, text: 'kpark added.' }
    const pages: string[] = []
    expect(await change('people.lock', { cluster: 'srv-lab-server', user: 'kpark' }, (p) => pages.push(p)))
      .toEqual({ said: 'kpark added.', note: false })
    expect(opened).toEqual([])
    expect(pages).toEqual([])
    expect(calls).toEqual([['people.lock', { cluster: 'srv-lab-server', user: 'kpark' }]])
  })
  it('files of others in the home folder: not done, and the window offers to keep the folder', async () => {
    answer = { done: false, text: "lee wasn't removed", keep_home: true }
    await expect(change('people.remove', { cluster: 'srv-lab-server', user: 'lee', home: true }, () => {}))
      .rejects.toThrow(KeepHome)
    expect(dialog).toContain("run(keep, 'people.remove', { user: keep, home: false })")
    // one state with the error it belongs to: opening Add a person, or any other change, clears both
    expect(dialog).toContain('const setError = useCallback((error: string, keep = \'\') => setProblem({ error, keep }), [])')
    expect(dialog).toContain("onClick={() => { setPeople({ adding: true }); setError('') }}")
    expect(P.removeKeep).toBe('Remove {user}, keep the folder')
  })
  it('done with something to know: said as a note', async () => {
    answer = { done: true, text: 'kpark is signed in now.', note: true }
    expect(await change('people.lock', { cluster: 'srv-lab-server', user: 'kpark' }, () => {}))
      .toEqual({ said: 'kpark is signed in now.', note: true })
    expect(dialog).toContain('{w.note ? <TriangleAlert')
  })
})
