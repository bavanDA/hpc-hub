// The Add a server window's choices: which key it uses, and Add server only after a good Check of what the form says.
import { describe, expect, it } from 'vitest'

import type { MyKey, ServerKeys } from '../../../types/clusters'
import type { Draft } from './draft'
import { addReady, addressFields, checkedFor, chosenKey, firstChoice, portOf } from './pick'

const key = (file: string): MyKey => ({ path: `/home/jdoe/.ssh/${file}`, file, kind: 'ed25519', made: 0, made_on: '',
  public: `ssh-ed25519 AAAA ${file}` })
const DEFAULT = key('id_ed25519')
const keys = (withDefault = true): ServerKeys => ({ default: withDefault ? DEFAULT : null, keys: [],
  new_name: 'hpchub_ed25519', new_exists: false })
const form = (change: Partial<Draft> = {}): Draft => ({ open: true, name: 'Lab server', host: 'lab.example.edu',
  user: 'jdoe', port: '22', choice: 'default', other: '', otherKey: null, made: null, left: false, ...change })

describe('pasting into Address', () => {
  it('"jdoe@host:2222" fills the user name and the port', () => {
    expect(addressFields('jdoe@host:2222')).toEqual({ host: 'host', user: 'jdoe', port: '2222' })
    expect(addressFields('jdoe@lab.example.edu')).toEqual({ host: 'lab.example.edu', user: 'jdoe' })
  })
  it('a plain host is left to the field', () => {
    expect(addressFields('lab.example.edu')).toBeNull()
  })
})

describe('the key choice', () => {
  it('starts at your default key, or at a new key when ~/.ssh has none', () => {
    expect(firstChoice(keys())).toBe('default')
    expect(firstChoice(keys(false))).toBe('new')
  })
  it('default: the key found in ~/.ssh', () => {
    expect(chosenKey(form({ choice: 'default' }), keys())).toBe(DEFAULT)
    expect(chosenKey(form({ choice: 'default' }), keys(false))).toBeNull()
  })
  it('another key: only once servers.use_key took the path typed now', () => {
    const lab = key('lab_ed25519')
    expect(chosenKey(form({ choice: 'other', other: lab.path, otherKey: null }), keys())).toBeNull()
    expect(chosenKey(form({ choice: 'other', other: lab.path, otherKey: lab }), keys())).toBe(lab)
    expect(chosenKey(form({ choice: 'other', other: '/home/jdoe/.ssh/other', otherKey: lab }), keys())).toBeNull()
  })
  it('new: none until Make it', () => {
    const made = key('hpchub_ed25519')
    expect(chosenKey(form({ choice: 'new' }), keys())).toBeNull()
    expect(chosenKey(form({ choice: 'new', made }), keys())).toBe(made)
  })
})

describe('Add server', () => {
  const now = checkedFor(form(), DEFAULT)
  it('is off before a Check, and after one that failed', () => {
    expect(addReady(null, now)).toBe(false)
    expect(addReady({ ok: false, for: now }, now)).toBe(false)
  })
  it('is on after a good Check of what the form says now', () => {
    expect(addReady({ ok: true, for: now }, now)).toBe(true)
  })
  it('goes off again when the address, port, user name or key changes', () => {
    const good = { ok: true, for: now }
    expect(addReady(good, checkedFor(form({ host: 'other.example.edu' }), DEFAULT))).toBe(false)
    expect(addReady(good, checkedFor(form({ port: '2222' }), DEFAULT))).toBe(false)
    expect(addReady(good, checkedFor(form({ user: 'abc123' }), DEFAULT))).toBe(false)
    expect(addReady(good, checkedFor(form(), key('lab_ed25519')))).toBe(false)
    expect(addReady(good, checkedFor(form({ name: 'Another name', port: ' 22 ' }), DEFAULT))).toBe(true)
  })
  it('the port is 1 to 65535, 22 when empty', () => {
    expect(portOf('')).toBe(22)
    expect(portOf('2222')).toBe(2222)
    expect(portOf('0')).toBeNull()
    expect(portOf('70000')).toBeNull()
    expect(portOf('22a')).toBeNull()
  })
})
