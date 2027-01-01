// The (i) next to Remember my password (2026-12-07, the owner approved hpc-hub-review/mockups/remember-password-info.html):
// it opens a short note under the box that says where a remembered password is kept on this system (the backend
// knows: clusters.password_store), what it is used for, and how to remove it. It opens on a click, not on hover, so
// the phone has it too, and clicking it leaves the box as it was. The desktop and the phone share these parts.
import { useEffect, useId, useState, type MouseEvent } from 'react'

import { t, type TextKey } from '../../i18n'
import { call } from '../../rpc'
import { noted } from '../report/recent'
import { CheckRow } from '../e/CheckRow'

/** Where this system keeps a remembered password (hpc_hub/core/credentials.py store_name). */
export type PasswordStore = 'gnome-keyring' | 'kwallet' | 'keychain' | 'windows' | 'phone' | 'none'

const NAMES: Record<Exclude<PasswordStore, 'phone' | 'none'>, TextKey> = {
  'gnome-keyring': 'clusters.passwordStore.gnomeKeyring',
  kwallet: 'clusters.passwordStore.kwallet',
  keychain: 'clusters.passwordStore.keychain',
  windows: 'clusters.passwordStore.windows',
}

/** The store by its name, for a line of text. */
export const storeName = (store: PasswordStore) =>
  t(store === 'phone' || store === 'none' ? 'clusters.passwordStore.phoneFile' : NAMES[store] ?? NAMES['gnome-keyring'])

/** The note's four lines for this store: on the phone the encrypted file has no name of its own. */
export function storeLines(store: PasswordStore): string[] {
  if (store === 'none') return [t('clusters.passwordStore.noKeyring')]
  if (store === 'phone') {
    return [t('clusters.passwordStore.savedOnPhone'), t('clusters.passwordStore.onlyUsed'),
      t('clusters.passwordStore.leaveUnchecked'), t('clusters.passwordStore.removeOnPhone')]
  }
  const name = t(NAMES[store] ?? NAMES['gnome-keyring'])
  return [t('clusters.passwordStore.savedIn', { store: name }), t('clusters.passwordStore.onlyUsed'),
    t('clusters.passwordStore.leaveUnchecked'), t('clusters.passwordStore.removeFrom', { store: name })]
}

let asked: Promise<PasswordStore | null> | null = null
const failed = noted<PasswordStore | null>('Could not ask where passwords are kept', null)

/** The store, asked once per window; null until the backend answers, and when it can't (then there is no (i)). */
export function usePasswordStore(): PasswordStore | null {
  const [store, setStore] = useState<PasswordStore | null>(null)
  useEffect(() => {
    let live = true
    asked ??= call<{ store: PasswordStore }>('clusters.password_store').then((a) => a.store)
      .catch((e: unknown) => { asked = null; return failed(e) })  // asked again by the next window
    void asked.then((s) => { if (live) setStore(s) })
    return () => { live = false }
  }, [])
  return store
}

/** The round (i): opens and closes the note. Not inside the checkbox, and its click goes no further, so the box
 * never changes; type="button", so in a form it never sends it. */
export function InfoButton({ open, onToggle, controls }: { open: boolean; onToggle: () => void; controls?: string }) {
  const label = t('clusters.passwordStore.whereKept')
  const press = (e: MouseEvent) => { e.stopPropagation(); e.preventDefault(); onToggle() }
  return (
    <button type="button" aria-label={label} title={label} aria-expanded={open} aria-controls={controls}
      onClick={press}
      className={`relative grid size-[18px] shrink-0 place-items-center rounded-full border-[1.5px] p-0 font-serif
        text-[11px] leading-none font-semibold after:absolute after:-inset-3 after:content-[''] hover:border-accent-text
        hover:text-accent-text ${open ? 'border-accent-text text-accent-text' : 'border-dim text-dim'}`}>i</button>
  )
}

/** The note under the row, one line a paragraph. */
export function StoreNote({ store, id, className = '' }: { store: PasswordStore; id?: string; className?: string }) {
  return (
    <div id={id} role="note" className={`rounded-[10px] bg-accent-soft px-3 py-2.5 text-[13px] ${className}`}>
      {storeLines(store).map((line) => <p key={line} className="mb-1.5 last:mb-0">{line}</p>)}
    </div>
  )
}

/** Remember my password with its (i), for a known store (the dialogs use RememberPassword). */
export function RememberPasswordRow({ checked, onChange, store }:
  { checked: boolean; onChange: (on: boolean) => void; store: PasswordStore | null }) {
  const [open, setOpen] = useState(false)
  const id = useId()
  // Linux without a keyring: nothing to remember it in, so no box that says it will
  if (store === 'none') return <p className="py-1.5 text-[13px] text-dim">{t('clusters.passwordStore.noKeyring')}</p>
  return (
    <CheckRow label={t('clusters.question.rememberPassword')} checked={checked} onChange={onChange}
      after={store ? <InfoButton open={open} onToggle={() => setOpen((o) => !o)} controls={id} /> : null}>
      {store && open && <StoreNote store={store} id={id} className="mt-0.5 mr-5 mb-2.5 ml-[52px]" />}
    </CheckRow>
  )
}

/** Remember my password, with the (i) that says where it is kept here. */
export function RememberPassword({ checked, onChange }: { checked: boolean; onChange: (on: boolean) => void }) {
  return <RememberPasswordRow checked={checked} onChange={onChange} store={usePasswordStore()} />
}
