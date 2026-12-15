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
import { addReady, addressFields, checkedFor, chosenKey, firstChoice, portOf } from './pick'
import { PutKey } from './PutKey'

/** Name, address, user name, port and a key; Check signs in with the key and reads the machine, and only then
 *  Add server is on. The form lives in draft.ts, so it is still there after the Terminal tab. */
export function AddServerDialog() {
  const toast = useToast()
  const d = useDraft()
  const [keys, setKeys] = useState<ServerKeys | null>(null)
  const [check, setCheck] = useState<{ result: ServerCheck; for: string } | null>(null)
  const [busy, setBusy] = useState<'' | 'check' | 'add'>('')
  const [error, setError] = useState('')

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
  const ready = addReady(check && { ok: check.result.ok, for: check.for }, now)
  const result = check && check.for === now ? check.result : null  // a Check of what the form says now
  const target = key && port ? { host: d.host.trim(), port, user: d.user.trim(), key: key.path } : null
  const canCheck = !!target && !!target.host && !!target.user && !busy
  const showPut = !!key && !!target?.host && !ready
    && (result?.reason === 'not_yet' || (d.choice === 'new' && !!d.made) || d.left)

  const edit = (change: Parameters<typeof setDraft>[0]) => { setDraft(change); setError('') }
  const onAddress = (text: string) => {
    const fields = addressFields(text)
    if (fields) edit(fields)
    return !!fields
  }

  const runCheck = () => {
    if (!canCheck) return
    setBusy('check')
    setError('')
    const asked = now
    call<ServerCheck>('servers.check', target)
      .then((result) => { setCheck({ result, for: asked }); setDraft({ left: false }) })
      .catch((e: Error) => setError(e.message))
      .finally(() => setBusy(''))
  }

  const add = () => {
    if (!ready || !target || !check) return
    setBusy('add')
    setError('')
    const name = d.name.trim() || target.host.slice(0, 60)  // a name has at most 60 characters (backend NAME_LIMIT)
    call<Cluster>('servers.add', { name, ...target, machine: check.result.machine ?? null,
      slurm: !!check.result.slurm })
      .then((c) => { addCluster(c); clearDraft(); toast(t('clusters.addServer.added', { name: c.name })) })
      .catch((e: Error) => { setError(e.message); setBusy('') })
  }

  const note = result ? null : check?.result.ok ? t('clusters.addServer.changed')
    : d.left ? t('clusters.addServer.back') : null

  return (
    <EDialog title={t('clusters.addServer.title')} width={720} onClose={clearDraft} actions={<>
      <EButton className="mr-auto" disabled={!canCheck} onClick={runCheck}>
        {busy === 'check' && <Spinner size={14} />}{t('clusters.addServer.check')}</EButton>
      <EButton onClick={clearDraft}>{t('common.cancel')}</EButton>
      <EButton kind="primary" disabled={!ready || !!busy} onClick={add}
        title={ready ? undefined : t('clusters.addServer.checkFirst')}>
        {busy === 'add' && <Spinner size={14} />}{t('clusters.addServer.add')}</EButton>
    </>}>
      <form className="flex flex-col gap-4 px-5 pb-2" onSubmit={(e) => { e.preventDefault(); runCheck() }}>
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
        {busy === 'check' && <p className="flex items-center gap-2 text-sm text-dim"><Spinner size={14} />
          {t('clusters.addServer.checking')}</p>}
        {busy !== 'check' && result && <CheckResult check={result} />}
        {busy !== 'check' && note && <p role="status" className="text-sm text-warn">{note}</p>}
        {error && <p className="text-sm text-bad">{error}</p>}
      </form>
    </EDialog>
  )
}
