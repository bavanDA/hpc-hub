import { Check, Copy } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t } from '../../../i18n'
import { call } from '../../../rpc'
import type { MyKey, ServerKeys } from '../../../types/clusters'
import { copyText } from '../../app/clipboard'
import { EButton } from '../../e/EButton'
import { EDialog } from '../../e/EDialog'
import { Spinner } from '../../ui/Spinner'
import { isKeyLine } from '../people/people'
import { setDraft } from './draft'
import { home } from './pick'

const pub = (path: string) => home(path.endsWith('.pub') ? path : `${path}.pub`)

/** Your public key with Copy; without a key in ~/.ssh, Make a new key (servers.make_key). Only ever one public key
 *  line (the backend checks it too): anything else shows as no key. */
export function JoinKey({ keys, made, busy, onMake }: {
  keys: ServerKeys; made: MyKey | null; busy: boolean; onMake: () => void
}) {
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState('')
  const shown = made ?? keys.default
  const key = shown && isKeyLine(shown.public) ? shown : null
  const copy = (line: string) => copyText(line)
    .then(() => { setCopied(true); setError(''); setTimeout(() => setCopied(false), 1500) })
    .catch((e: Error) => setError(e.message))
  const file = `~/.ssh/${keys.new_name}`
  return (
    <div>
      <div className="rounded-lg border border-line bg-card">
        {key
          ? <div className="flex items-start gap-3 px-3.5 py-2.5">
              <div className="min-w-0 flex-1">
                <div className="font-semibold">{t('clusters.join.yourKey')}</div>
                <div className="truncate font-mono text-sm text-dim">{pub(key.path)}</div>
                <code className="mt-1.5 block rounded-md bg-pill px-2.5 py-1.5 font-mono text-xs break-all text-dim
                  select-text">{key.public}</code>
              </div>
              <EButton small icon={copied ? Check : Copy} onClick={() => copy(key.public)}>
                {copied ? t('common.copied') : t('common.copy')}</EButton>
            </div>
          : <div className="flex items-center gap-3 px-3.5 py-2.5">
              <div className="min-w-0 flex-1">
                <div className="font-semibold">{t('clusters.join.none')}</div>
                <div className="text-sm text-dim">{keys.new_exists ? t('clusters.join.noneThere', { file })
                  : t('clusters.join.noneText', { file })}</div>
              </div>
              <EButton small kind="primary" disabled={busy} onClick={onMake}>
                {busy && <Spinner size={14} />}
                {keys.new_exists ? t('clusters.join.use') : t('clusters.join.make')}</EButton>
            </div>}
      </div>
      {error && <p className="pt-1.5 text-sm text-bad">{error}</p>}
    </div>
  )
}

/** Join a server, for the person who doesn't run it: send your public key to the one who does, and add the server
 *  with the user name you get back. Add a server opens with the key shown here picked. */
export function JoinDialog({ onClose }: { onClose: () => void }) {
  const [keys, setKeys] = useState<ServerKeys | null>(null)
  const [made, setMade] = useState<MyKey | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    call<ServerKeys>('servers.keys').then(setKeys).catch((e: Error) => setError(e.message))
  }, [])

  const make = () => {
    setBusy(true)
    setError('')
    call<MyKey>('servers.make_key').then(setMade).catch((e: Error) => setError(e.message)).finally(() => setBusy(false))
  }
  const addServer = () => {
    onClose()
    setDraft(made ? { open: true, choice: 'new', made } : { open: true })
  }

  return (
    <EDialog title={t('clusters.join.title')} width={560} onClose={onClose} actions={<>
      <EButton className="mr-auto" onClick={addServer}>{t('clusters.addServer.open')}</EButton>
      <EButton kind="primary" onClick={onClose}>{t('common.done')}</EButton>
    </>}>
      <div className="flex flex-col gap-4 px-5 pb-2">
        <p className="text-dim">{t('clusters.join.send')}</p>
        {keys ? <JoinKey keys={keys} made={made} busy={busy} onMake={make} />
          : !error && <div className="grid h-24 place-items-center"><Spinner /></div>}
        <p className="text-sm text-dim">{t('clusters.join.then')}</p>
        {error && <p className="text-sm text-bad">{error}</p>}
      </div>
    </EDialog>
  )
}
