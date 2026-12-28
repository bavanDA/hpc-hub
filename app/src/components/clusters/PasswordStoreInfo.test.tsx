// The (i) next to Remember my password (2026-12-07, hpc-hub-review/mockups/remember-password-info.html): hidden at
// first, opened and closed by a click, never changing the box, naming this system's own store, and the phone's file.
// There is no DOM here, so the row is drawn by calling its parts, with React's useState kept in this file, and a
// click runs the onClick handlers from the element up through the rows around it, as a browser would.
import { isValidElement, type ReactElement, type ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { en } from '../../i18n'
import phoneQuestions from '../../../../mobile/src/parts/Questions.tsx?raw'
import { RememberPasswordRow, storeLines, type PasswordStore } from './PasswordStoreInfo'
import question from './QuestionDialog.tsx?raw'
import settings from './settings/LoginPart.tsx?raw'
import wrong from './WrongPasswordDialog.tsx?raw'

let state: unknown[] = []
let hook = 0
vi.mock('react', async (real) => {
  const react = await real<typeof import('react')>()
  return {
    ...react,
    useState: (first: unknown) => {
      const at = hook++
      if (!(at in state)) state[at] = typeof first === 'function' ? (first as () => unknown)() : first
      return [state[at], (v: unknown) => { state[at] = typeof v === 'function' ? (v as (o: unknown) => unknown)(state[at]) : v }]
    },
    useId: () => 'note-id',
  }
})
vi.mock('../../rpc', () => ({ call: () => Promise.reject(new Error('not in tests')) }))

const S = en.clusters.passwordStore
type El = ReactElement<Record<string, unknown>>

/** The element with function components drawn, down to plain elements. */
function draw(node: ReactNode): ReactNode {
  if (Array.isArray(node)) return node.map(draw)
  if (!isValidElement(node)) return node
  const el = node as El
  if (typeof el.type === 'function') return draw((el.type as (p: unknown) => ReactNode)(el.props))
  const props: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(el.props)) props[k] = isValidElement(v) || Array.isArray(v) ? draw(v as ReactNode) : v
  return { ...el, props } as El
}

/** The elements from the top down to the first one that matches. */
function pathTo(node: unknown, match: (e: El) => boolean): El[] | null {
  if (Array.isArray(node)) {
    for (const n of node) { const p = pathTo(n, match); if (p) return p }
    return null
  }
  if (!isValidElement(node)) return null
  const el = node as El
  if (match(el)) return [el]
  for (const v of Object.values(el.props)) { const p = pathTo(v, match); if (p) return [el, ...p] }
  return null
}

function row(store: PasswordStore | null, checked: boolean, onChange: (on: boolean) => void) {
  hook = 0
  return draw(<RememberPasswordRow checked={checked} onChange={onChange} store={store} />)
}

/** A click on the first element that matches: its onClick, then each one around it, until one stops it. */
function click(tree: ReactNode, match: (e: El) => boolean) {
  const path = pathTo(tree, match)
  if (!path) throw new Error('nothing to click')
  let stopped = false
  const event = { stopPropagation: () => { stopped = true }, preventDefault: () => {} }
  for (const el of path.reverse()) {
    if (stopped) break
    const onClick = el.props.onClick as ((e: unknown) => void) | undefined
    onClick?.(event)
  }
}

const html = (tree: ReactNode) => renderToStaticMarkup(tree as ReactElement).replaceAll('&#x27;', "'")
  .replaceAll('&quot;', '"')
const info = (e: El) => e.props['aria-label'] === S.whereKept
const box = (e: El) => e.props.role === 'checkbox'

beforeEach(() => { state = [] })

describe('the (i) next to Remember my password', () => {
  it('is there, with its note hidden at first', () => {
    const out = html(row('gnome-keyring', false, () => {}))
    expect(out).toContain('aria-label="Where is my password kept?"')
    expect(out).toContain('aria-expanded="false"')
    expect(out).not.toContain(S.onlyUsed)
  })

  it('opens the note on a click, and closes it on the next', () => {
    click(row('gnome-keyring', false, () => {}), info)
    const open = html(row('gnome-keyring', false, () => {}))
    expect(open).toContain('aria-expanded="true"')
    for (const line of storeLines('gnome-keyring')) expect(open).toContain(line)
    click(row('gnome-keyring', false, () => {}), info)
    const closed = html(row('gnome-keyring', false, () => {}))
    expect(closed).toContain('aria-expanded="false"')
    expect(closed).not.toContain(S.onlyUsed)
  })

  it("doesn't change the box, and isn't inside it, while a click on the box still does", () => {
    const changed = vi.fn()
    click(row('keychain', false, changed), info)
    click(row('keychain', false, changed), info)
    expect(changed).not.toHaveBeenCalled()
    expect(pathTo(pathTo(row('keychain', false, changed), box)!.at(-1), info)).toBeNull()
    click(row('keychain', false, changed), box)
    expect(changed).toHaveBeenCalledWith(true)
    expect(html(row('keychain', true, () => {}))).toContain('aria-checked="true"')
  })

  it('is no button in a form: it never sends the password', () => {
    expect(pathTo(row('keychain', false, () => {}), info)!.at(-1)!.props.type).toBe('button')
  })

  it('gives way to a plain line where the computer has no keyring to keep a password in', () => {
    const out = html(row('none', false, () => {}))
    expect(out).toContain('This computer has no keyring, so HPC Hub keeps your password only until you quit it.')
    expect(out).not.toContain(en.clusters.question.rememberPassword)
    expect(out).not.toContain(S.whereKept)
  })

  it("isn't shown until the backend says where passwords are kept", () => {
    const out = html(row(null, false, () => {}))
    expect(out).toContain(en.clusters.question.rememberPassword)
    expect(out).not.toContain(S.whereKept)
  })
})

describe("the note names this system's own store", () => {
  it.each([
    ['gnome-keyring', 'GNOME Keyring'],
    ['kwallet', 'KWallet'],
    ['keychain', 'Keychain'],
    ['windows', 'Windows Credential Manager'],
  ] as const)('%s: %s', (store, name) => {
    click(row(store, false, () => {}), info)
    const out = html(row(store, false, () => {}))
    expect(out).toContain(`HPC Hub saves your password in ${name}, your system's password store.`)
    expect(out).toContain(`To remove your password from ${name}, open the cluster's Settings and select "Forget saved password".`)
  })

  it('in the four lines the owner chose, one a paragraph', () => {
    expect(storeLines('gnome-keyring')).toEqual([
      "HPC Hub saves your password in GNOME Keyring, your system's password store.",
      'Your saved password is only used to sign in to this cluster and its VPN.',
      "Leave this box unchecked and HPC Hub won't save your password.",
      'To remove your password from GNOME Keyring, open the cluster\'s Settings and select "Forget saved password".',
    ])
    click(row('gnome-keyring', false, () => {}), info)
    expect(html(row('gnome-keyring', false, () => {})).match(/<p /g)).toHaveLength(4)
  })

  it("on the phone, an encrypted file on this phone, removed without naming a store", () => {
    expect(storeLines('phone')).toEqual([
      'HPC Hub saves your password in an encrypted file on this phone.',
      'Your saved password is only used to sign in to this cluster and its VPN.',
      "Leave this box unchecked and HPC Hub won't save your password.",
      'To remove your password, open the cluster\'s Settings and select "Forget saved password".',
    ])
  })

  it('Forget saved password, which line 4 points to, is in the cluster\'s Settings', () => {
    expect(S.removeFrom).toContain(`"${en.clusters.login.forget}"`)
    expect(settings).toContain('copy.forget} danger onPress={onForget}')
  })

  it('has no dashes', () => {
    expect(JSON.stringify(S)).not.toMatch(/[–—]/)
  })
})

describe('every Remember my password has it', () => {
  it('the password question and the wrong-password window', () => {
    expect(question).toContain('<RememberPassword checked={remember} onChange={setRemember} />')
    expect(wrong).toContain('<RememberPassword checked={remember} onChange={setKept} />')
  })

  it('the phone', () => {
    expect(phoneQuestions).toContain('<InfoButton open={info} onToggle={() => setInfo((o) => !o)}')
    expect(phoneQuestions).toContain('<StoreNote store={store}')
    expect(phoneQuestions).toContain('const store = usePasswordStore()')
    expect(phoneQuestions).toMatch(/<\/label>\s*\{store && <InfoButton/)  // outside the box's label: it leaves the box
  })
})
