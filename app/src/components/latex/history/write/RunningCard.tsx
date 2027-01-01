import { Loader2 } from 'lucide-react'

import { t, type TextKey, tn } from '../../../../i18n'
import { Button } from '../../../ui/Button'
import { AgentIcon } from '../agent/AgentIcon'
import { agentOf } from '../agent/labels'
import { Seconds } from '../ui/Seconds'
import type { Job } from '../useAssist'

const WORDS: Record<Job['kind'], [TextKey, TextKey]> = {
  write: ['latex.history.runningCard.write', 'latex.history.runningCard.writeHint'],
  check: ['latex.history.runningCard.check', 'latex.history.runningCard.checkHint'],
  ask: ['latex.history.runningCard.ask', 'latex.history.runningCard.askHint'],
}
export function RunningCard({ job, onCancel }: { job: Job; onCancel: () => void }) {
  const [title, hint] = WORDS[job.kind].map((k) => t(k))
  const a = job.about
  const covers = a?.files !== undefined ? t('latex.history.runningCard.covers', { files: tn('latex.history.runningCard.files', a.files),
    lines: tn('latex.history.runningCard.lines', a.lines ?? 0) })
    : a?.notes !== undefined ? tn('latex.history.runningCard.openNotes', a.notes) : a?.title ?? ''
  return (
    <div role="status" className="menu-in stays pointer-events-auto rounded-xl border border-line bg-raised px-3.5 py-3
      shadow-[var(--shadow-dialog)]">
      <div className="flex items-center gap-2.5"><Loader2 size={15} className="animate-spin text-dim" />
        <b className="flex-1">{title}</b><span className="text-sm text-dim"><Seconds from={job.started} /></span></div>
      <div className="mt-1.5 ml-6 flex items-center gap-1.5 text-[12.5px] text-dim">
        <AgentIcon agent={agentOf(job.label)} size={11} />
        <span className="truncate">{[job.label, job.node && t('latex.history.runningCard.node', { node: job.node }), covers].filter(Boolean).join(' · ')}</span></div>
      <div className="mt-2.5 ml-6 flex items-center gap-2">
        <span className="flex-1 text-[12.5px] leading-[17px] text-dim">{job.stage === 'starting' || job.stage === 'preparing'
          ? t('latex.history.runningCard.reading') : hint}</span>
        <Button size="sm" kind="ghost" onClick={onCancel}>{t('common.cancel')}</Button></div>
    </div>
  )
}
