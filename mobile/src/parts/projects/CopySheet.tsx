// Copy or sync a project to another cluster: where it goes, how (Globus cluster to cluster, or through this phone),
// what to leave behind, and which Claude chats come along. Same calls as the desktop's CopyDialog.
import { Check } from 'lucide-react'
import { useEffect, useState, type ReactNode } from 'react'

import { size as formatSize } from '@shared/components/files/format'
import { placeKind, placeLabel } from '@shared/components/files/placeWords'
import { askTaken, type There } from '@shared/components/files/taken'
import { Spinner } from '@shared/components/ui/Spinner'
import { useEvent } from '@shared/hooks'
import { t } from '@shared/i18n'
import { call } from '@shared/rpc'
import type { CopyPlan, CopyTargets, Place, Places, Project } from '@shared/types/projects'
import { MainButton, PickerSheet, Row, Segments, Dialog } from '../../ui'
import { useAskForNode } from '../AskForNode'
import { shortCluster, wrapPath } from '../code/util'
import { startFolder } from '@shared/components/projects/copyInto'
import { FolderPicker } from './FolderPicker'

type How = 'globus' | 'phone'
const BIG = 5 * 1024 ** 3

const inside = (into: string, path: string) => into === path || into.startsWith(path.replace(/\/+$/, '') + '/')

/** A titled part of the sheet: a small grey title over its rows. */
function Step({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="pt-5">
      <h3 className="px-5 pb-1.5 text-xs font-semibold tracking-wide text-dim uppercase">{title}</h3>
      {children}
    </section>
  )
}

const NOTE = 'px-5 pt-2 text-sm text-dim'

/** A row you tick: name on the left, its size on the right. */
function Tick({ title, size, checked, onChange }:
  { title: string; size: number; checked: boolean; onChange: (on: boolean) => void }) {
  return (
    <button role="checkbox" aria-checked={checked} onClick={() => onChange(!checked)}
      className="flex min-h-14 w-full items-center gap-3 border-b border-line px-5 py-2 text-left active:bg-pressed">
      <span className={`grid size-6 shrink-0 place-items-center rounded-md border-2 ${
        checked ? 'border-accent bg-accent text-on-accent' : 'border-line-strong'}`}>{checked && <Check size={16} />}</span>
      <span className="min-w-0 flex-1 break-all">{title}</span>
      <span className="shrink-0 font-medium tabular-nums">{formatSize(size)}</span>
    </button>
  )
}

export function CopySheet({ p, onClose, onStarted }:
  { p: Project; onClose: () => void; onStarted: (ids: string[], text: string) => void }) {
  const [info, setInfo] = useState<CopyTargets | null>(null)
  const [plan, setPlan] = useState<CopyPlan | null>(null)
  const [planError, setPlanError] = useState('')
  const [to, setTo] = useState('')
  const [into, setInto] = useState<string | null>(null)  // null: startFolder's pick
  const [how, setHow] = useState<How>('phone')
  const [keep, setKeep] = useState<Record<string, boolean>>({})
  const [chats, setChats] = useState<Record<string, boolean>>({})
  const [found, setFound] = useState<{ cluster: string; storage: Place[] }>({ cluster: '', storage: [] })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState<'' | 'to' | 'folder'>('')

  useEffect(() => {
    call<CopyTargets>('projects.copy_targets', { id: p.id }).then((got) => {
      const dst = got.targets.find((x) => x.id === got.copy_to) ?? got.targets.find((x) => !x.same) ?? got.targets[0]
      setInfo(got)
      setTo(dst?.id ?? '')
      setHow(dst && !dst.globus_missing ? 'globus' : 'phone')  // cluster to cluster: no phone data, no waiting
    }).catch((e: Error) => setError(e.message))
    call<CopyPlan>('projects.copy_plan', { id: p.id }).then((got) => {
      setPlan(got)
      setKeep(Object.fromEntries(got.parts.map((x) => [x.name, x.keep])))
    }).catch((e: Error) => setPlanError(e.message))
  }, [p.id])

  useEvent<{ id: string; connected: boolean }>('session', (s) => setInfo((got) => got && {
    ...got, targets: got.targets.map((x) => x.id === s.id ? { ...x, connected: s.connected } : x) }))

  const dst = info?.targets.find((x) => x.id === to)
  useEffect(() => {
    if (!dst?.connected) return
    const cluster = dst.id
    call<Places>('projects.places', { cluster }).then((pl) => setFound({ cluster, storage: pl.storage }))
      .catch(() => {})
  }, [dst?.id, dst?.connected])

  const spots = dst?.connected && found.cluster === dst.id ? found.storage : []
  const intoPath = (into ?? (info ? startFolder(p, info, dst, spots) : '~')).trim() || '~'
  const spot = spots.filter((s) => inside(intoPath, s.path)).sort((a, b) => b.path.length - a.path.length)[0]
  const missing = how === 'globus' && !dst?.same ? dst?.globus_missing ?? '' : ''
  const files = (plan?.parts ?? []).filter((x) => keep[x.name]).reduce((n, x) => n + x.size, 0)
  const picked = (plan?.chats ?? []).filter((c) => chats[c.id])
  const same = !!dst?.same
  const sync = how === 'globus' && !same

  const nodeFirst = useAskForNode()
  const start = () => {
    if (!dst) return
    if (!dst.connected) return setError(t('phone.projects.connectFirst', { cluster: shortCluster(dst.name) }))
    setBusy(true)
    call<There[]>('projects.copy_taken', { id: p.id, to: dst.id, into: intoPath }).then(askTaken).then((got) => {
      if (!got) { setBusy(false); return }  // closed without an answer
      return send(dst, Object.values(got.answers)[0] ?? '')
    }).catch((e: Error) => { setError(e.message); setBusy(false) })
  }
  const send = (dst: CopyTargets['targets'][number], exists: string) =>
    call<{ id: string; chats: string }>('projects.copy', {
      id: p.id, exists, to: dst.id, into: intoPath, how: sync ? 'globus' : 'laptop', size: files,
      skip: (plan?.parts ?? []).filter((x) => !keep[x.name]).map((x) => x.name), chats: picked.map((c) => c.id),
    }).then((r) => {
      onStarted([r.id, r.chats].filter(Boolean),
        t('phone.projects.copy.copying', { name: p.name, cluster: shortCluster(dst.name) }))
      onClose()
    })
  // on its own cluster the copy runs there, on your compute node: never on the login node
  const go = () => (dst?.same ? nodeFirst.guard(dst.id, t('phone.projects.copy.theCopy'), start) : start())

  const pickFolder = () => dst?.connected ? setOpen('folder')
    : setError(t('phone.projects.connectFirst', { cluster: shortCluster(dst?.name ?? '') }))

  let what = t('phone.projects.copy.measuring')
  if (planError || plan?.parts_error) what = t('phone.projects.copy.couldNotMeasure',
    { error: planError || plan?.parts_error || '' })
  else if (plan) what = t('phone.projects.copy.untick')

  return (
    <>
      <Dialog title={t('phone.projects.copy.title', { name: p.name })} onClose={onClose} actions={
        <MainButton disabled={!dst || !!missing || busy} onClick={go}>
          {busy ? <Spinner /> : plan ? t('phone.projects.copy.buttonSize', { size: formatSize(files) })
            : t('phone.projects.copy.button')}</MainButton>}>
        {!info ? <div className="grid h-40 place-items-center">
            {error ? <p className="text-bad">{error}</p> : <Spinner size={24} />}</div>
          : (
          <>
            <Step title={t('phone.projects.copy.whereTo')}>
              <div className="border-t border-line">
                <Row label={t('phone.projects.cluster')} opens onPress={() => setOpen('to')}
                  value={!dst ? t('phone.projects.pickOne')
                    : dst.same ? t('phone.projects.copy.anotherFolder', { cluster: shortCluster(dst.name) })
                    : dst.connected ? shortCluster(dst.name)
                    : t('phone.projects.notConnectedValue', { cluster: shortCluster(dst.name) })} />
              </div>
              {spots.length > 0 && (
                <div className="px-5 pt-3">
                  <Segments label={t('phone.projects.copy.into')} value={spot?.path ?? ''} options={spots.map((s) => [s.path, placeLabel(s)] as const)}
                    onChange={(path) => {
                      const s = spots.find((x) => x.path === path)
                      if (s && !inside(intoPath, s.path)) setInto(s.path)
                    }} />
                  {spot && placeKind(spot) === 'scratch' && (
                    <p className="pt-2 text-sm text-dim">{t('phone.projects.copy.scratchNote')}</p>
                  )}
                </div>
              )}
              <div className="mt-3 border-t border-line">
                <Row label={t('phone.projects.copy.landsIn')} opens onPress={pickFolder} value={<span className="font-mono text-sm break-words">
                  {wrapPath(`${intoPath.replace(/\/+$/, '')}/${info.name}`)}</span>} />
              </div>
            </Step>

            {same ? <p className={NOTE}>{t('phone.projects.copy.sameNote', { cluster: shortCluster(dst?.name ?? '') })}</p>
              : <Step title={t('phone.projects.copy.how')}>
              <div className="px-5">
                <Segments label={t('phone.projects.copy.how')} value={how} onChange={setHow}
                  options={[['globus', 'Globus'], ['phone', t('phone.projects.copy.throughPhone')]] as const} />
              </div>
              <p className={NOTE}>
                {sync ? t('phone.projects.copy.syncNote') : t('phone.projects.copy.phoneNote')}
                {!sync && files > BIG && ` ${t('phone.projects.copy.globusFaster')}`}</p>
              {missing && <p className={NOTE}>{t('phone.projects.copy.globusNeeds', { what: missing })}</p>}
            </Step>}

            <Step title={t('phone.projects.copy.whatToTake')}>
              <div className="border-t border-line">
                {plan?.parts.map((x) => (
                  <Tick key={x.name} title={x.name} size={x.size} checked={!!keep[x.name]}
                    onChange={(v) => setKeep({ ...keep, [x.name]: v })} />
                ))}
              </div>
              <p className={NOTE}>{what}</p>
            </Step>

            {plan && (plan.chats.length > 0 || plan.chats_error) && (
              <Step title={t('phone.projects.copy.claudeChats')}>
                <div className="border-t border-line">
                  {plan.chats.map((c) => (
                    <Tick key={c.id} title={c.name} size={c.size} checked={!!chats[c.id]}
                      onChange={(v) => setChats({ ...chats, [c.id]: v })} />
                  ))}
                </div>
                <p className={NOTE}>{plan.chats_error
                  ? t('phone.projects.copy.couldNotReadChats', { error: plan.chats_error })
                  : t('phone.projects.copy.tickChats')}</p>
              </Step>
            )}
            {error && <p className="px-5 pt-4 select-text text-bad">{error}</p>}
          </>
        )}
      </Dialog>
      {nodeFirst.sheet}

      {open === 'to' && info && (
        <PickerSheet title={t('phone.projects.copy.copyTo')} value={to} onClose={() => setOpen('')}
          onPick={(v) => {
            setTo(v)
            setInto(null)
            setError('')
            if (info.targets.find((x) => x.id === v)?.globus_missing) setHow('phone')
          }}
          options={info.targets.map((x) => ({ value: x.id,
            label: x.same ? t('phone.projects.copy.anotherFolder', { cluster: shortCluster(x.name) }) : shortCluster(x.name),
            hint: x.same ? t('phone.projects.copy.likeProject')
              : x.connected ? t('phone.projects.connected') : t('phone.projects.notConnected') }))} />
      )}
      {open === 'folder' && dst && (
        <FolderPicker cluster={dst} start={intoPath} onPick={setInto} onClose={() => setOpen('')} />
      )}
    </>
  )
}
