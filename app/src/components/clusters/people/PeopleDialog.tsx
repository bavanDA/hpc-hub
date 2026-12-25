import { Check, RefreshCw, TriangleAlert } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { t, tx } from '../../../i18n'
import { useGo } from '../../../nav'
import { call } from '../../../rpc'
import type { Cluster, People, Person } from '../../../types/clusters'
import { EButton } from '../../e/EButton'
import { EDialog } from '../../e/EDialog'
import { Spinner } from '../../ui/Spinner'
import { AddKey } from './AddKey'
import { AddPerson } from './AddPerson'
import { firstName, formCheck } from './people'
import { PeopleTable } from './PeopleTable'
import { RemoveDialog } from './RemoveDialog'
import { change, closePeople, getPeople, KeepHome, setForm, setPeople, usePeople } from './store'

/** Giving sudo asks first: they can change anything on the server and read every file. */
export function SudoDialog({ person, onGive, onClose }: { person: Person; onGive: () => void; onClose: () => void }) {
  return (
    <EDialog title={t('clusters.people.sudoTitle', { user: person.user })} width={440} above onClose={onClose}
      actions={<>
        <EButton autoFocus className="flex-1" onClick={onClose}>{t('common.cancel')}</EButton>
        <EButton kind="danger" className="flex-1" onClick={() => { onClose(); onGive() }}>
          {t('clusters.people.sudoGive')}</EButton>
      </>}>
      <p className="px-5 pb-2 text-dim">{t('clusters.people.sudoText')}</p>
    </EDialog>
  )
}

/** People on a server you added: everyone with an account there, and Add a person. Each change runs with sudo on
 *  the server; when sudo wants your password it runs in a Terminal tab instead, and this window comes back saying
 *  to finish there and Refresh. */
export function PeopleDialog({ cluster: c }: { cluster: Cluster }) {
  const go = useGo()
  const w = usePeople()
  const [list, setList] = useState<People | null>(null)
  const [busy, setBusy] = useState('')  // the user name a change runs for; '+' while adding
  // keep: the user name to remove without their home folder. Part of the error, so the offer never outlives its words
  const [{ error, keep }, setProblem] = useState({ error: '', keep: '' })
  const setError = useCallback((error: string, keep = '') => setProblem({ error, keep }), [])
  const [ask, setAsk] = useState<null | { sudo: Person } | { remove: Person }>(null)

  const load = useCallback(() => call<People>('people.list', { cluster: c.id })
    .then((l) => {
      setList(l)
      // the person added in the Terminal tab is on the list now: what to tell them is said, not Finish there
      const added = getPeople().added
      if (added && l.people.some((p) => p.user === added.user)) setPeople({ left: false })
    })
    .catch((e: Error) => setError(e.message)), [c.id, setError])
  useEffect(() => { load() }, [load])

  const refresh = () => { setPeople({ left: false, said: '', note: false }); setList(null); setError(''); load() }

  const run = (user: string, method: string, params: Record<string, unknown>) => {
    setBusy(user)
    setError('')
    setPeople({ said: '', note: false, added: null })
    return change(method, { cluster: c.id, ...params }, go)
      .then(async (done) => { if (done) { await load(); setPeople({ left: false, ...done }) } })
      // the list again: a change that failed half way shows what the server has now
      .catch(async (e: Error) => { await load(); setError(e.message, e instanceof KeepHome ? user : '') })
      .finally(() => setBusy(''))
  }

  const taken = list?.people.map((p) => p.user) ?? []
  const check = formCheck(w.form, taken, c.name)
  const add = () => {
    if (!check.ready || busy) return
    const f = w.form
    const person = { user: f.user.trim(), name: f.name.trim() }
    setBusy('+')
    setError('')
    change('people.add', { cluster: c.id, ...person, key: f.key.trim(), sudo: f.sudo }, go)
      .then(async (done) => {
        setPeople({ adding: false, added: person, form: { name: '', user: '', userTyped: false, key: '', sudo: false } })
        if (done) { await load(); setPeople({ left: false, ...done }) }
      })
      // the list again here too: no answer in time can still have made the account
      .catch(async (e: Error) => { await load(); setError(e.message) })
      .finally(() => setBusy(''))
  }

  const admin = !!list?.admin
  const waiting = admin ? list.people.filter((p) => p.key === false && !p.you) : []
  const added = w.added && list?.people.some((p) => p.user === w.added!.user) ? w.added : null
  const title = w.adding ? t('clusters.people.addTitle', { name: c.name }) : t('clusters.people.title', { name: c.name })

  const actions = w.adding ? <>
    <EButton className="ml-auto" onClick={() => { setPeople({ adding: false }); setError('') }}>
      {t('common.cancel')}</EButton>
    <EButton kind="primary" disabled={!check.ready || !!busy} onClick={add}>
      {busy === '+' && <Spinner size={14} />}{t('clusters.people.addPerson')}</EButton>
  </> : <>
    <EButton className="mr-auto" icon={RefreshCw} disabled={!!busy} onClick={refresh}>{t('common.refresh')}</EButton>
    <EButton kind="primary" disabled={!admin || !!busy} onClick={() => { setPeople({ adding: true }); setError('') }}>
      {t('clusters.people.add')}</EButton>
  </>

  return (
    <EDialog title={title} width={820} onClose={closePeople} actions={actions}
      onBack={w.adding ? () => { setPeople({ adding: false }); setError('') } : undefined}>
      {w.adding
        ? <AddPerson form={w.form} taken={taken} server={c.name} onChange={setForm} onSubmit={add} />
        : <div className="flex flex-col gap-4 px-5 pb-2">
            {!list && !error && <div className="grid h-32 place-items-center"><Spinner /></div>}
            {list && !list.admin && <p className="text-sm text-warn">{t('clusters.people.noSudo', { name: c.name })}</p>}
            {list && <PeopleTable people={list.people} admin={admin} busy={busy}
              onSudo={(p, on) => (on ? setAsk({ sudo: p }) : run(p.user, 'people.set_sudo', { user: p.user, on }))}
              onLock={(p) => run(p.user, p.locked ? 'people.unlock' : 'people.lock', { user: p.user })}
              onRemove={(p) => setAsk({ remove: p })}>
              {waiting.map((p) => <AddKey key={p.user} person={p} disabled={!!busy}
                onAdd={(key) => run(p.user, 'people.add_key', { user: p.user, key })} />)}
            </PeopleTable>}
          </div>}
      <div className="flex flex-col gap-1 px-5 pb-2 text-sm" role="status">
        {w.left && <p className="font-semibold text-warn">{t('clusters.people.terminal')}</p>}
        {!w.adding && !w.left && (w.said || added) && <p className="flex items-center gap-1.5">
          {w.note ? <TriangleAlert size={16} className="shrink-0 text-warn" />
            : <Check size={16} className="shrink-0 text-ok" />}
          <span>{w.said}{w.said && added && ' '}{added && tx('clusters.people.tellThem',
            { first: firstName(added), user: <span className="font-mono select-text">{added.user}</span> })}</span></p>}
        {error && <p className="text-bad">{error}</p>}
        {keep && <EButton className="self-start" disabled={!!busy}
          onClick={() => run(keep, 'people.remove', { user: keep, home: false })}>
          {t('clusters.people.removeKeep', { user: keep })}</EButton>}
      </div>
      {ask && 'sudo' in ask && <SudoDialog person={ask.sudo} onClose={() => setAsk(null)}
        onGive={() => run(ask.sudo.user, 'people.set_sudo', { user: ask.sudo.user, on: true })} />}
      {ask && 'remove' in ask && <RemoveDialog person={ask.remove} onClose={() => setAsk(null)}
        onRemove={(home) => run(ask.remove.user, 'people.remove', { user: ask.remove.user, home })} />}
    </EDialog>
  )
}
