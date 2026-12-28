// The desktop's jobs table as a phone's list, two lines a job: its name and state, then its id with the node or why it
// waits, and the time used. Ticks to cancel several, ⋮ (Details, Cancel job, which asks first). Cores, memory and SU
// are in the details. Over the list: pick all, and sort by name, state or time.
import { Check, ChevronDown, ChevronUp, MoreVertical } from 'lucide-react'

import { jobNote } from '@shared/components/backup/ended'
import type { Sort } from '@shared/components/jobs/columns'
import { reasonText, stateName, timeShare } from '@shared/components/jobs/format'
import { LIVE } from '@shared/components/jobs/states'
import { shortStartEstimate } from '@shared/components/jobs/startTime'
import { shortId } from '@shared/components/jobs/tasks'
import { Meter } from '@shared/components/ui/Meter'
import { t, type TextKey } from '@shared/i18n'
import type { Job } from '@shared/types/jobs'
import { Menu, StatusDot, type Tone } from '../../ui'

const stop = (e: React.SyntheticEvent) => e.stopPropagation()

function tone(state: string): Tone {
  const st = state.split(' ')[0]
  if (st === 'RUNNING') return 'on'
  if (['PENDING', 'CONFIGURING', 'COMPLETING'].includes(st)) return 'busy'
  return ['FAILED', 'TIMEOUT', 'OUT_OF_MEMORY', 'NODE_FAIL', 'BOOT_FAIL', 'DEADLINE'].includes(st) ? 'error' : 'off'
}

/** A tick, 20 px to see and 44 to touch. */
function Tick({ label, checked, onChange }: { label: string; checked: boolean; onChange: () => void }) {
  return (
    <button type="button" role="checkbox" aria-checked={checked} aria-label={label} onClick={onChange}
      className="grid size-11 shrink-0 place-items-center">
      <span className={`grid size-5 place-items-center rounded-[5px] border-[1.5px] ${
        checked ? 'border-accent bg-accent text-on-accent' : 'border-line-strong'}`}>
        {checked && <Check size={14} strokeWidth={3} />}</span>
    </button>
  )
}

function TimeUsed({ job: j }: { job: Job }) {
  if (j.state === 'PENDING') {
    const est = shortStartEstimate(j.estimated_start)
    return <span className="text-dim">{est ? t('clusters.jobs.timeUsed.startsIn', { when: est }) : t('phone.jobs.list.notStarted')}</span>
  }
  return (
    <span className="flex items-center gap-1.5 whitespace-nowrap tabular-nums">
      {j.limit_seconds > 0 && <Meter value={timeShare(j)} label={t('phone.jobs.list.timeUsed')} className="w-[22px] shrink-0" />}
      {j.elapsed_text}
    </span>
  )
}

export function JobHead({ sort, onSort, jobs, picked, onPick }: {
  sort: Sort; onSort: (s: Sort) => void; jobs: Job[]; picked: Set<string>; onPick: (ids: Set<string>) => void
}) {
  const mine = jobs.filter((j) => j.cancellable).map((j) => j.job_id)
  const all = mine.length > 0 && mine.every((id) => picked.has(id))
  const by = (key: Sort['key'], title: TextKey) => (
    <button type="button" aria-pressed={sort.key === key}
      onClick={() => onSort({ key, desc: sort.key === key ? !sort.desc : false })}
      className={`flex h-11 items-center gap-0.5 rounded-md px-2 ${sort.key === key ? 'text-text' : ''} active:bg-pressed`}>
      {t(title)}{sort.key === key && (sort.desc ? <ChevronDown size={14} /> : <ChevronUp size={14} />)}
    </button>
  )
  return (
    <div className="flex h-11 shrink-0 items-center border-y border-line pr-2 text-sm text-dim">
      {mine.length > 0 ? <Tick label={t('phone.jobs.list.pickAll')} checked={all}
        onChange={() => onPick(new Set(all ? [] : mine))} />
        : <span className="w-3 shrink-0" />}
      <span className="flex-1">{mine.length > 0 ? t('phone.jobs.list.all') : ''}</span>
      <span className="pr-1">{t('phone.jobs.list.sort')}</span>
      {by('name', 'phone.jobs.list.name')}{by('state', 'phone.jobs.list.state')}{by('time', 'phone.jobs.list.time')}
    </div>
  )
}

export function JobRow({ job: j, showUser, anyCancel, picked, onPick, onOpen, onCancel }: {
  job: Job; showUser: boolean; anyCancel: boolean; picked: boolean; onPick: () => void; onOpen: () => void
  onCancel: () => void
}) {
  const look = tone(j.state)
  return (
    <div onClick={onOpen} className={`flex min-h-16 items-center border-b border-line py-2 pr-1 ${anyCancel ? '' : 'pl-4'}
      active:bg-pressed ${picked ? 'bg-selected' : ''}`}>
      {anyCancel && <div className="w-11 shrink-0 self-start" onClick={stop}>
        {j.cancellable && <Tick label={t('phone.jobs.list.pickJob', { id: j.job_id })} checked={picked} onChange={onPick} />}</div>}
      <div className="flex min-w-0 flex-1 flex-col gap-0.5 py-1">
        <div className="flex items-baseline gap-3">
          <span className="min-w-0 flex-1 font-medium [overflow-wrap:anywhere]">{j.name}
            {j.from_app && <span className="ml-2 text-sm font-normal whitespace-nowrap text-dim">HPC Hub</span>}</span>
          <span className={`flex shrink-0 items-center gap-1.5 text-sm font-semibold ${look === 'error' ? 'text-bad' : ''}`}>
            <StatusDot tone={look} />{stateName(j.state)}</span>
        </div>
        {!LIVE.has(j.state) && jobNote(j.name) && <p className="text-sm text-dim">{jobNote(j.name)}</p>}
        <div className="flex items-baseline gap-3 text-sm text-dim">
          <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
            <span className="tabular-nums">{shortId(j.job_id)}</span>
            {showUser && <> · {j.user}</>}
            {j.gpu && <> · {j.gpu}</>}
            {j.reason ? <> · {reasonText(j.reason)}</>
              : j.where && <> · <span className="font-mono text-text">{j.where}</span></>}
          </span>
          <span className="shrink-0"><TimeUsed job={j} /></span>
        </div>
      </div>
      {anyCancel && (
        <div className="size-11 shrink-0" onClick={stop}>
          {j.cancellable && <Menu label={t('phone.jobs.list.actions')} trigger={<MoreVertical size={18} />}
            className="grid size-11 place-items-center rounded-md text-dim active:bg-pressed"
            groups={[[{ label: t('phone.jobs.list.details'), onClick: onOpen },
              { label: t('phone.jobs.list.cancel'), danger: true, onClick: onCancel }]]} />}
        </div>
      )}
    </div>
  )
}
