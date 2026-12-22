import { EllipsisVertical, FileText, Pencil, Play, Trash2 } from 'lucide-react'

import { t } from '../../i18n'
import type { ScheduleStatus } from '../../types/schedules'
import { ItemRow } from '../e/ItemRow'
import { StatusDot } from '../e/StatusDot'
import { Switch } from '../e/Switch'
import { Menu } from '../projects/Menu'
import { Spinner } from '../ui/Spinner'
import { computeText, isBackupCheck, localWhen, notRenewed, status } from './format'

export function ScheduleRow({ st, busy, onToggle, onRun, onLog, onEdit, onDelete }: {
  st: ScheduleStatus; busy: boolean; onToggle: (on: boolean) => void; onRun: () => void; onLog: () => void
  onEdit: () => void; onDelete: () => void
}) {
  const s = status(st)
  const backup = isBackupCheck(st)
  const where = st.folder.replace(/\/+$/, '') === '~' ? t('terminals.schedules.row.home') : st.folder
  const what = backup ? [t('terminals.schedules.row.backupAgent'), t('terminals.schedules.row.scratch'), st.when] : [st.agent_name, where, st.when]
  const how = [s.kind === 'ok' ? '' : s.note, st.last_run ? t('terminals.schedules.row.lastRun', { when: localWhen(st.last_run) }) : t('terminals.schedules.row.notRun'),
    computeText(st.compute)].filter(Boolean)
  return (
    <ItemRow title={st.task} onPress={onEdit}
      label={<span className="font-medium">{backup ? t('terminals.schedules.row.weeklyCheck') : st.name}</span>}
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
                label={st.enabled ? t('terminals.schedules.row.isOn', { name: st.name }) : t('terminals.schedules.row.isPaused', { name: st.name })} /></span>}
        <Menu label={t('terminals.schedules.row.actions', { name: st.name })} trigger={<EllipsisVertical size={18} />}
          className="grid size-9 place-items-center rounded-md text-dim hover:bg-hover" groups={[[
            { label: t('terminals.schedules.row.runNow'), icon: Play, onClick: onRun },
            { label: t('terminals.schedules.row.lastAnswer'), icon: FileText, onClick: onLog },
            { label: backup ? t('terminals.schedules.row.changeInBackup') : t('common.edit'), icon: Pencil, onClick: onEdit },
          ], [{ label: t('common.delete'), icon: Trash2, danger: true, onClick: onDelete }]]} />
      </>} />
  )
}
