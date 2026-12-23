import { useState } from 'react'

import { t } from '../../i18n'
import type { Job } from '../../types/jobs'
import { jobNote } from '../backup/ended'
import { StatusPill } from '../ui/StatusPill'
import { type Column, NUMBERS } from './columns'
import { shortId } from './tasks'
import { memText, reasonText, stateName } from './format'
import { RowMenu } from './RowMenu'
import { startEstimate } from './startTime'
import { LIVE } from './states'
import { Tick } from './Tick'
import { TimeUsed } from './TimeUsed'

export function JobRow({ job: j, cols, anyCancel, picked, now, onPick, onOpen, onCancel }: {
  job: Job; cols: Column[]; anyCancel: boolean; picked: boolean; now?: number; onPick: () => void; onOpen: () => void
  onCancel: () => void
}) {
  const [menu, setMenu] = useState(false)
  const cell = (c: Column): React.ReactNode => {
    switch (c.key) {
      case 'id': return <span className="text-dim" title={j.job_id}>{shortId(j.job_id)}</span>
      case 'name': return (
        <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
          <span className="min-w-0 [overflow-wrap:anywhere]">{j.name}</span>
          {/* the HPC Hub mark goes under the name when the two don't fit */}
          {j.from_app && <span className="text-sm whitespace-nowrap text-dim">HPC Hub</span>}
          {!LIVE.has(j.state) && jobNote(j.name)
            && <span className="text-sm whitespace-normal text-dim">{jobNote(j.name)}</span>}
        </span>)
      case 'user': return <span className="text-dim">{j.user}</span>
      case 'state': return <StatusPill state={j.state}>{stateName(j.state)}</StatusPill>
      case 'time': return <TimeUsed job={j} />
      case 'res': return <>{j.cpus} · {memText(j.mem)}
        {j.gpu && <span className="block text-sm text-dim">{j.gpu}</span>}</>
      case 'su': return <span className={j.factor === 0 ? 'text-dim' : ''}>{j.su}</span>  // factor 0: free, in any language
      case 'where': {
        if (j.state === 'PENDING') {
          const full = startEstimate(j.estimated_start, now)
          const text = full ? full.charAt(0).toUpperCase() + full.slice(1) : t('clusters.jobs.row.noEstimate')
          return <>
            <span className="block w-[220px] whitespace-normal @max-[820px]:w-[150px]"
              title={full ? t('clusters.jobs.timeUsed.estimatedTitle', { when: full }) : undefined}>{text}</span>
            {j.reason && <span className="block w-[220px] text-sm whitespace-normal text-dim @max-[820px]:w-[150px]">
              {reasonText(j.reason)}</span>}</>
        }
        return <span className="block max-w-[180px] font-mono text-sm whitespace-normal [overflow-wrap:anywhere]">
          {j.where}</span>
      }
      default: return null
    }
  }
  return (
    <tr onClick={onOpen}
      className={`group h-11 cursor-default border-b border-line hover:bg-hover ${picked ? 'bg-selected' : ''}`}>
      {anyCancel && <td className="w-10 pl-4" onClick={(e) => e.stopPropagation()}>
        {j.cancellable && <Tick label={t('clusters.jobs.row.pick', { id: j.job_id })} checked={picked}
          onChange={onPick} />}</td>}
      {cols.map((c) => (
        <td key={c.key} className={`px-3 ${c.grow ? 'py-1.5' : 'whitespace-nowrap'}
          ${NUMBERS.has(c.key) ? 'tabular-nums' : ''} ${anyCancel ? '' : 'first:pl-4'} ${c.right ? 'text-right' : ''}
          ${c.grow ? 'max-w-0 min-w-[160px]' : ''}`}>{cell(c)}</td>
      ))}
      {anyCancel && (
        <td className={`sticky right-0 pr-2 pl-1 text-right ${picked  // solid, so the row's tint shows the same here
          ? '[background:linear-gradient(var(--color-selected),var(--color-selected)),var(--color-window)]'
          : 'bg-window group-hover:bg-hover'}`}>
          {j.cancellable && <RowMenu open={menu} setOpen={setMenu} onDetails={onOpen} onCancel={onCancel} />}
        </td>
      )}
    </tr>
  )
}
