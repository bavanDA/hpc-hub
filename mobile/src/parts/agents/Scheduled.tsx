// Agents › Scheduled (experimental): an agent that runs a task by itself, like cleaning the code every night at
// 02:00. Each one is a Slurm job that waits for its time, so it runs with your phone off. The desktop's page.
import { AlarmClock, CircleAlert, EllipsisVertical, FileText, Pencil, Play, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { useState } from 'react'

import { useActiveCluster } from '@shared/components/clusters/active'
import { NotConnected } from '@shared/components/clusters/NotConnected'
import { Switch } from '@shared/components/e/Switch'
import { computeText, isBackupCheck, localWhen, notRenewed, status } from '@shared/components/schedules/format'
import { LogDialog } from '@shared/components/schedules/LogDialog'
import { useSchedules } from '@shared/components/schedules/useSchedules'
import { Spinner } from '@shared/components/ui/Spinner'
import { t } from '@shared/i18n'
import { useGo } from '@shared/nav'
import { call } from '@shared/rpc'
import type { ScheduleStatus } from '@shared/types/schedules'
import { BackLayer, Button, ConfirmDialog, EmptyState, IconBtn, ItemRow, List, Menu, PageBar, StatusDot, useToast } from '../../ui'
import { ScheduleDialog } from './ScheduleDialog'

type Open = { kind: 'edit'; st: ScheduleStatus | null } | { kind: 'log' | 'delete'; st: ScheduleStatus }

export function Scheduled() {
  const toast = useToast()
  const { cluster: active, session, connected } = useActiveCluster()
  const cluster = active?.id ?? ''
  const goPage = useGo()
  const { list, setList, options, error, loading, load } = useSchedules(cluster, connected)
  const [busy, setBusy] = useState('')  // the schedule being switched, run or deleted
  const [open, setOpen] = useState<Open | null>(null)
  const name = active?.name ?? cluster

  const act = <T,>(st: ScheduleStatus, method: string, params: Record<string, unknown>, done: (r: T) => string) => {
    setBusy(st.name)
    call<T>(method, { cluster, name: st.name, ...params })
      .then((r) => { toast(done(r)); if (Array.isArray(r)) setList(r as ScheduleStatus[]); else load() })
      .catch((e: Error) => toast(t('phone.agents.failed', { error: e.message })))
      .finally(() => setBusy(''))
  }
  const toggle = (st: ScheduleStatus, on: boolean) => act(st, 'schedules.toggle', { enabled: on },
    () => t(on ? 'phone.agents.scheduled.isOn' : 'phone.agents.scheduled.isPaused', { name: st.name }))
  const runNow = (st: ScheduleStatus) => act<{ job: string }>(st, 'schedules.run_now', {},
    (r) => r.job ? t('phone.agents.scheduled.startedJob', { name: st.name, job: r.job })
      : t('phone.agents.scheduled.started', { name: st.name }))
  const remove = (st: ScheduleStatus) => act(st, 'schedules.delete', {},
    () => t('phone.agents.scheduled.deleted', { name: st.name }))

  let body
  if (active && (!connected || error.startsWith('Connect to'))) body = <div className="h-[60vh]"><NotConnected
    cluster={active} session={session} what={t('phone.agents.scheduled.what')} /></div>
  else if (error) body = <EmptyState icon={CircleAlert} title={t('phone.agents.scheduled.couldNotLoad')} text={error}
    report />
  else if (!list) body = <div className="grid h-64 place-items-center"><Spinner size={24} /></div>
  else if (!list.length) body = <EmptyState icon={AlarmClock} title={t('phone.agents.scheduled.noneTitle')}
    text={t('phone.agents.scheduled.noneText', { cluster: name })} />
  else body = (
    <>
      <List>
        {list.map((st) => <ScheduleRow key={st.name} st={st} busy={busy === st.name}
          onToggle={(on) => toggle(st, on)} onRun={() => runNow(st)} onLog={() => setOpen({ kind: 'log', st })}
          onEdit={() => isBackupCheck(st) ? goPage('backup', { cluster }) : setOpen({ kind: 'edit', st })}
          onDelete={() => setOpen({ kind: 'delete', st })} />)}
      </List>
      <p className="px-5 pt-2 text-sm text-dim">{t('phone.agents.scheduled.runsAt')}</p>
    </>
  )

  return (
    <>
      <PageBar>
        <span className="flex-1" />
        {connected && <>
          {loading && list && <Spinner />}
          <IconBtn icon={RefreshCw} label={t('common.refresh')} onClick={load} />
          <Button kind="primary" icon={Plus} disabled={!list || !options}
            onClick={() => setOpen({ kind: 'edit', st: null })}>{t('phone.agents.scheduled.new')}</Button>
        </>}
      </PageBar>
      <div className="min-h-0 flex-1 overflow-y-auto pb-6">{body}</div>
      {open?.kind === 'edit' && options && active && (
        <ScheduleDialog cluster={active} options={options} editing={open.st} onClose={() => setOpen(null)}
          onSaved={(l, n) => { setOpen(null); setList(l); toast(t('phone.agents.scheduled.saved', { name: n })) }} />
      )}
      {open?.kind === 'log' && (
        <BackLayer onBack={() => setOpen(null)}>
          <LogDialog cluster={cluster} name={open.st.name} onClose={() => setOpen(null)} />
        </BackLayer>
      )}
      {open?.kind === 'delete' && (
        <ConfirmDialog title={t('phone.agents.scheduled.deleteTitle', { name: open.st.name })} danger
          keep={t('phone.agents.keepIt')} confirm={t('common.delete')}
          text={t('phone.agents.scheduled.deleteText')} onClose={() => setOpen(null)}
          onConfirm={() => remove(open.st)} />
      )}
    </>
  )
}

function ScheduleRow({ st, busy, onToggle, onRun, onLog, onEdit, onDelete }: {
  st: ScheduleStatus; busy: boolean; onToggle: (on: boolean) => void; onRun: () => void; onLog: () => void
  onEdit: () => void; onDelete: () => void
}) {
  const s = status(st)
  const backup = isBackupCheck(st)
  const where = st.folder.replace(/\/+$/, '') === '~' ? t('phone.agents.scheduled.homeFolder') : st.folder
  const what = backup ? [t('phone.agents.scheduled.backupAgent'), t('phone.agents.scheduled.scratch'), st.when]
    : [st.agent_name, where, st.when]
  const how = [s.kind === 'ok' ? '' : s.note,
    st.last_run ? t('phone.agents.scheduled.lastRun', { when: localWhen(st.last_run) })
      : t('phone.agents.scheduled.notRunYet'),
    computeText(st.compute)].filter(Boolean)
  return (
    <ItemRow onPress={onEdit} label={<span className="font-medium">
      {backup ? t('phone.agents.scheduled.weeklyCheck') : st.name}</span>}
      sub={<>
        <span className="flex items-center gap-1.5">
          <StatusDot tone={s.kind === 'ok' ? 'busy' : s.kind === 'warn' ? 'error' : st.enabled ? 'on' : 'off'} />
          {[s.label, ...what].join(' · ')}</span>
        <span className="block">{how.join(' · ')}</span>
        {st.problem && <span className="block">{notRenewed(st.problem)}</span>}
      </>}
      trailing={<>
        {busy ? <span className="grid size-10 place-items-center"><Spinner /></span>
          : <span className="grid h-10 w-12 place-items-center">
              <Switch checked={st.enabled} onChange={onToggle}
                label={t(st.enabled ? 'phone.agents.scheduled.isOn' : 'phone.agents.scheduled.isPaused',
                  { name: st.name })} /></span>}
        <Menu label={t('phone.agents.scheduled.actionsFor', { name: st.name })} trigger={<EllipsisVertical size={18} />}
          className="grid size-9 place-items-center rounded-md text-dim active:bg-pressed" groups={[[
            { label: t('phone.agents.scheduled.runOnce'), icon: Play, onClick: onRun },
            { label: t('phone.agents.scheduled.lastAnswer'), icon: FileText, onClick: onLog },
            { label: backup ? t('phone.agents.scheduled.changeInBackup') : t('common.edit'), icon: Pencil,
              onClick: onEdit },
          ], [{ label: t('common.delete'), icon: Trash2, danger: true, onClick: onDelete }]]} />
      </>} />
  )
}
