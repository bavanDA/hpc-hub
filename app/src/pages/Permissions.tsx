import { CircleAlert, RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'

import { useActiveCluster } from '../components/clusters/active'
import { ClustersWait } from '../components/clusters/ClustersWait'
import { shortName } from '../components/clusters/loginCopy'
import { NotConnected } from '../components/clusters/NotConnected'
import { Confirm } from '../components/e/Confirm'
import { EButton } from '../components/e/EButton'
import { EmptyState } from '../components/e/EmptyState'
import { EPage } from '../components/e/EPage'
import { IconBtn } from '../components/e/IconBtn'
import { SaveAsk } from '../components/e/SaveAsk'
import { saveThen } from '../components/e/saveThen'
import { Section } from '../components/e/Section'
import { ToggleRow } from '../components/e/ToggleRow'
import { askLabel } from '../components/permissions/asks'
import { Commands } from '../components/permissions/Commands'
import { draftOf, type Draft } from '../components/permissions/draft'
import { lockOk } from '../components/permissions/lock'
import { LockSection } from '../components/permissions/LockSection'
import { LockSetupDialog } from '../components/permissions/LockSetupDialog'
import { Spinner } from '../components/ui/Spinner'
import { useToast } from '../components/useToast'
import { useEvent } from '../hooks'
import { t } from '../i18n'
import { setLeaveGuard } from '../nav'
import { call } from '../rpc'
import type { Session } from '../types'
import type { ClaudePermissions } from '../types/permissions'

export function Permissions() {
  const toast = useToast()
  const { clusters, cluster: active, session, connected, error: clustersError } = useActiveCluster()
  const cluster = active?.id ?? ''
  const [perm, setPerm] = useState<ClaudePermissions | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [lockDialog, setLockDialog] = useState<'setup' | 'off' | null>(null)
  useEffect(() => { setPerm(null); setDraft(null); setError('') }, [cluster])  // another cluster picked
  const [leaving, setLeaving] = useState<(() => void) | null>(null)  // a move held until you answer

  const show = (p: ClaudePermissions) => { setPerm(p); setDraft(draftOf(p)); setError('') }
  const load = useCallback(() => {
    if (!cluster || !connected) return
    setLoading(true)
    call<ClaudePermissions>('permissions.get', { cluster })
      .then(show).catch((e: Error) => { setPerm(null); setDraft(null); setError(e.message) })
      .finally(() => setLoading(false))
  }, [cluster, connected])
  useEffect(load, [load])
  useEvent<Session>('session', (s) => { if (s.id === cluster && s.state === 'Connected' && !perm) load() })

  const dirty = useMemo(() => !!perm && !!draft && JSON.stringify(draftOf(perm)) !== JSON.stringify(draft),
    [perm, draft])
  const name = active ? shortName(active) : cluster
  useEffect(() => {
    if (!dirty) return
    setLeaveGuard((proceed) => { setLeaving(() => proceed); return true })
    return () => setLeaveGuard(null)
  }, [dirty])
  const allowed = useMemo(() => new Set(draft?.allowed), [draft])
  const edit = (part: Partial<Draft>) => setDraft((d) => d && { ...d, ...part })
  const tick = (cmds: string[], on: boolean) => {
    const next = new Set(allowed)
    cmds.forEach((c) => (on ? next.add(c) : next.delete(c)))
    edit({ allowed: [...next].sort() })
  }
  const numbersOk = !draft || !perm?.lock.set_up || lockOk(draft.lock)

  /** true once saved; a failed save says why and answers false */
  const save = (): Promise<boolean> => {
    if (!draft || !perm) return Promise.resolve(false)
    setSaving(true)
    return call<ClaudePermissions>('permissions.save', { cluster, allowed: draft.allowed, trash: draft.trash,
      ask: draft.ask, accept_edits: draft.accept_edits, lock_config: perm.lock.set_up ? draft.lock : null })
      .then((p) => { show(p); toast(t('app.permissionsPage.saved', { name })); return true })
      .catch((e: Error) => { toast(t('app.permissionsPage.couldNotSave', { error: e.message })); return false })
      .finally(() => setSaving(false))
  }
  // leaving with changes: Save goes on once saved (a failed save stays here), Don't save goes on, Cancel stays
  const proceed = (go: () => void) => () => { setLeaveGuard(null); go() }
  // The lock edits settings.json too: read it again before anything saves over it
  const lockDone = (message: string) => { setLockDialog(null); toast(message); load() }
  const lockAction = (method: string, message: string) => call(method, { cluster })
    .then(() => lockDone(message)).catch((e: Error) => lockDone(t('app.permissionsPage.couldNotDo', { error: e.message })))

  let body
  if (!active) body = <ClustersWait clusters={clusters} error={clustersError} className="h-64" />
  else if (!connected || error.startsWith('Connect to')) body = <div className="h-[60vh]"><NotConnected
    cluster={active} session={session} what={t('app.permissionsPage.what')} /></div>
  else if (error) body = <EmptyState icon={CircleAlert} title={t('app.permissionsPage.couldNotRead')} text={error} report />
  else if (!perm || !draft) body = <div className="grid h-64 place-items-center"><Spinner size={24} /></div>
  else body = (
    <div className="-mt-5">
      <Section title={t('app.permissionsPage.claude')}>
        <ToggleRow label={t('app.permissionsPage.acceptEdits')} checked={draft.accept_edits}
          onChange={(v) => edit({ accept_edits: v })} />
        <ToggleRow label={t('app.permissionsPage.trash')} sub={t('app.permissionsPage.trashNote')} checked={draft.trash}
          onChange={(v) => edit({ trash: v })} />
      </Section>
      <Section title={t('app.permissionsPage.askFirst')}>
        {perm.asks.map((a) => (
          <div key={a.key} title={a.hint}>
            <ToggleRow label={askLabel(a.key, a.label)} checked={draft.ask.includes(a.key)}
              onChange={(v) => edit({ ask: v ? [...draft.ask, a.key].sort() : draft.ask.filter((k) => k !== a.key) })} />
          </div>
        ))}
      </Section>
      <Commands groups={perm.groups} custom={draft.custom} allowed={allowed} onChange={tick}
        onAdd={(cmd) => edit({ custom: [...draft.custom, cmd], allowed: [...draft.allowed, cmd].sort() })} />
      <LockSection status={perm.lock} config={draft.lock} onConfig={(lock) => edit({ lock })}
        onSetUp={() => setLockDialog('setup')} onOff={() => setLockDialog('off')}
        onUnlock={() => lockAction('permissions.lock_reset', t('app.permissionsPage.unlocked'))} />
      {perm.own_files?.map((f) => <p key={f.file} className="px-5 pt-5 text-sm">{f.file}: {f.note}</p>)}
      <p className="px-5 pt-5 text-sm text-dim">{t('app.permissionsPage.others')}</p>
      <p className="px-5 pt-3 text-sm text-dim">{t('app.permissionsPage.unattended')}</p>
    </div>
  )

  return (
    <EPage actions={connected && <>
      {loading && <Spinner />}
      <IconBtn icon={RefreshCw} label={t('app.permissionsPage.reload')} onClick={load} />
      <EButton kind="primary" disabled={!dirty || saving || !numbersOk} onClick={() => void save()}>
        {saving && <Spinner size={14} />}{t('common.save')}</EButton>
    </>}>
      {body}
      {lockDialog === 'setup' && <LockSetupDialog cluster={cluster} name={name} onClose={() => setLockDialog(null)}
        onDone={lockDone} />}
      {leaving && (
        <SaveAsk onClose={() => setLeaving(null)} onDiscard={proceed(leaving)}
          onSave={() => void saveThen(() => (numbersOk ? save() : Promise.resolve(false)), proceed(leaving))} />
      )}
      {lockDialog === 'off' && (
        <Confirm title={t('app.permissionsPage.lockOffAsk', { name })} keep={t('app.permissionsPage.keepLock')}
          act={t('app.permissionsPage.turnOff')}
          onClose={() => setLockDialog(null)} onAct={() => lockAction('permissions.lock_off', t('app.permissionsPage.lockIsOff'))}>
          <p>{t('app.permissionsPage.lockOffText')}</p>
        </Confirm>
      )}
    </EPage>
  )
}
