import { ExternalLink, X } from 'lucide-react'

import { t, tn } from '../../i18n'
import type { Task } from '../../types/globus'
import { openLink } from '../app/openLink'
import { size } from '../files/format'
import { IconButton } from '../ui/IconButton'
import { Pill } from '../ui/Pill'
import { Row } from '../ui/Row'
import { shortDate } from './format'
import { TaskIcon } from './TaskIcon'
import { TaskProgress } from './TaskProgress'
import { reason, state } from './taskState'

export function TaskRow({ t: task, onCancel, names }:
  { t: Task; onCancel: (id: string) => void; names: Record<string, string> }) {
  const [label, kind] = state(task)
  const files = !task.files ? t('clusters.globus.task.counting')
    : task.files_done === task.files ? tn('clusters.globus.task.files', task.files)
    : t('clusters.globus.task.filesDone', { done: task.files_done, all: task.files })
  const rate = task.active && task.rate ? ` · ${t('clusters.globus.task.rate', { size: size(task.rate) })}` : ''
  const failed = task.status === 'FAILED' && !task.cancelled
  return (
    <Row prefix={<TaskIcon t={task} />}
      title={<span className="font-medium">{task.label.replace(/^HPC Hub /, '')}</span>}
      subtitle={<>
        <span>{names[task.source] ?? task.source} → {names[task.destination] ?? task.destination}</span>
        <span className="block">{failed ? t('clusters.globus.task.failed', { reason: reason(task) })
          : <>{size(task.bytes)} · {files}{rate} · {shortDate(task.request_time)}</>}</span>
        {task.active && <TaskProgress t={task} />}
      </>}
      suffix={<div className="flex items-center gap-1">
        <Pill kind={kind}>{label}</Pill>
        {task.active && <IconButton icon={X} label={t('clusters.globus.task.cancel')} size={16}
          onClick={() => onCancel(task.task_id)} />}
        {failed && <IconButton icon={ExternalLink} label={t('clusters.globus.task.openInGlobus')} size={16}
          onClick={() => openLink(`https://app.globus.org/activity/${task.task_id}`)} />}
      </div>} />
  )
}
