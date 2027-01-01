import { useEffect, useState } from 'react'

import { t } from '../../../i18n'
import { call } from '../../../rpc'
import type { Cluster, ServerCheck, ServerKeys } from '../../../types/clusters'
import { EButton } from '../../e/EButton'
import { EDialog } from '../../e/EDialog'
import { Field } from '../../e/Field'
import { Spinner } from '../../ui/Spinner'
import { useToast } from '../../useToast'
import { addCluster } from '../store'
import { CheckResult } from './CheckResult'
import { clearDraft, setDraft, useDraft } from './draft'
import { KeyChoice } from './KeyChoice'
import { addressFields, checkedFor, chosenKey, firstChoice, portOf } from './pick'
import { PutKey } from './PutKey'
import { useTrust } from './useTrust'

/** Name, address, user name, port and a key; Add server signs in with the key and reads the machine, and adds it
 *  only if that worked; else it says why. A server this computer doesn't know shows its key first (useTrust) (2026-12-15 owner: "just add server is enough, when I click on add server,
 *  it would check it as well"; there was a Check button first). The form lives in draft.ts, so it is still there
 *  after the Terminal tab. */
export function AddServerDialog() {
  const toast = useToast()
  const d = useDraft()
  const [keys, setKeys] = useState<ServerKeys | null>(null)
  const [check, setCheck] = useState<{ result: ServerCheck; for: string } | null>(null)
  const [busy, setBusy] = useState<'' | 'key' | 'check' | 'add'>('')
  const [error, setError] = useState('')
  const { trusted, ask } = useTrust(d.name.trim())

  useEffect(() => {
    call<ServerKeys>('servers.keys')
      .then((k) => {
        setKeys(k)
        // a key made before the Terminal tab stays picked; else the default key, or a new one
        if (!d.choice) setDraft({ choice: firstChoice(k) })
      })
      .catch((e: Error) => setError(e.message))
  }, [])  // eslint-disable-line react-hooks/exhaustive-deps

  const key = chosenKey(d, keys)
  const now = checkedFor(d, key)
  const port = portOf(d.port)
  const result = check && check.for === now ? check.result : null  // the last try, of what the form says now
  const target = key && port ? { host: d.host.trim(), port, user: d.user.trim(), key: key.path } : null
  const canAdd = !!target && !!target.host && !!target.user && !busy
  const showPut = !!key && !!target?.host && !result?.ok
    && (result?.reason === 'not_yet' || (d.choice === 'new' && !!d.made) || d.left)

  const edit = (change: Parameters<typeof setDraft>[0]) => { setDraft(change); setError('') }
  const onAddress = (text: string) => {
    const fields = addressFields(text)
    if (fields) edit(fields)
    return !!fields
  }

  // sign in and read the machine, then add it with what was read; a sign-in that didn't work adds nothing
  const add = () => {
    if (!canAdd || !target) return
    setBusy('key')
    setError('')
    const asked = now
    const name = d.name.trim() || target.host.slice(0, 60)  // a name has at most 60 characters (backend NAME_LIMIT)
    trusted(target)
      .then((yes) => {
        if (!yes) return null
        setBusy('check')
        return call<ServerCheck>('servers.check', target)
      })
      .then((result) => {
        if (!result) return setBusy('')  // not trusted: nothing was sent, and the form stays
        setCheck({ result, for: asked })
        setDraft({ left: false })
        if (!result.ok) return setBusy('')
        setBusy('add')
        return call<Cluster>('servers.add', { name, ...target, machine: result.machine ?? null, slurm: !!result.slurm })
          .then((c) => { addCluster(c); clearDraft(); toast(t('clusters.addServer.added', { name: c.name })) })
      })
      .catch((e: Error) => { setError(e.message); setBusy('') })
  }

  const note = result ? null : d.left ? t('clusters.addServer.back') : null

  return (<>
    <EDialog title={t('clusters.addServer.title')} width={720} onClose={clearDraft} actions={<>
      <EButton onClick={clearDraft}>{t('common.cancel')}</EButton>
      <EButton kind="primary" disabled={!canAdd} onClick={add}>
        {!!busy && <Spinner size={14} />}{t('clusters.addServer.add')}</EButton>
    </>}>
      <form className="flex flex-col gap-4 px-5 pb-2" onSubmit={(e) => { e.preventDefault(); add() }}>
        <div className="grid grid-cols-[1.2fr_1.6fr_1fr_0.6fr] gap-2.5 max-sm:grid-cols-2">
          <Field label={t('clusters.addServer.name')} value={d.name} autoFocus
            placeholder={t('clusters.addServer.namePlaceholder')} onChange={(e) => edit({ name: e.target.value })} />
          <Field label={t('clusters.addServer.address')} value={d.host} placeholder="lab.example.edu"
            onChange={(e) => edit({ host: e.target.value })}
            onPaste={(e) => { if (onAddress(e.clipboardData.getData('text'))) e.preventDefault() }}
            onBlur={(e) => onAddress(e.target.value)} />
          <Field label={t('clusters.addServer.user')} value={d.user} placeholder="jdoe" autoComplete="username"
            onChange={(e) => edit({ user: e.target.value })} />
          <Field label={t('clusters.addServer.port')} value={d.port} inputMode="numeric" placeholder="22"
            aria-invalid={port === null} onChange={(e) => edit({ port: e.target.value })} />
        </div>
        <button type="submit" hidden />
        <KeyChoice keys={keys} d={d} onPicked={() => setError('')} />
        {showPut && target && key && <PutKey target={target} publicKey={key.public} />}
        {(busy === 'key' || busy === 'check') && <p className="flex items-center gap-2 text-sm text-dim"><Spinner size={14} />
          {t(busy === 'key' ? 'clusters.addServer.readingKey' : 'clusters.addServer.checking')}</p>}
        {(!busy || busy === 'add') && result && <CheckResult check={result} />}
        {(!busy || busy === 'add') && note && <p role="status" className="text-sm text-warn">{note}</p>}
        {error && <p className="text-sm text-bad">{error}</p>}
      </form>
    </EDialog>
    {ask}
  </>)
}
