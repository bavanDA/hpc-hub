import { useState } from 'react'

import { call } from '../../../rpc'
import type { HostKey } from '../../../types/clusters'
import { TrustKey } from './TrustKey'

type Address = { host: string; port: number; user?: string }

/** Before anything is sent to a server: its key is read, and when this computer doesn't know it, shown to you.
 *  trusted(address) is true once the key is known or you trusted it, false when you cancelled; it fails when the
 *  server can't be reached. ask is the window, to put in the page. */
export function useTrust(name?: string) {
  const [open, setOpen] = useState<{ found: HostKey; done: (yes: boolean) => void } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const trusted = async ({ host, port, user = '' }: Address): Promise<boolean> => {
    const found = await call<HostKey>('servers.host_key', { host, port, user })
    if (found.state === 'known') return true
    if (found.state === 'unreachable') throw new Error(found.text)
    setError('')
    return new Promise((done) => setOpen({ found, done }))
  }
  const end = (yes: boolean) => { open?.done(yes); setOpen(null); setBusy(false) }
  const trust = () => {
    if (!open || open.found.state !== 'new') return
    const { host, port, fingerprint } = open.found
    setBusy(true)
    setError('')
    call('servers.trust_key', { host, port, fingerprint }).then(() => end(true))
      .catch((e: Error) => { setError(e.message); setBusy(false) })
  }
  const ask = open && <TrustKey name={name} found={open.found} busy={busy} error={error} onTrust={trust}
    onCancel={() => { if (!busy) end(false) }} />
  return { trusted, ask }
}
