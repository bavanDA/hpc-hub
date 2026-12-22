import { BellRing, CircleAlert, CircleCheck, FileText } from 'lucide-react'

import { t } from '../../i18n'
import type { CopyResult, Progress } from '../../types/backup'
import { useClusters } from '../clusters/store'
import { EButton } from '../e/EButton'
import { ItemRow } from '../e/ItemRow'
import { List } from '../e/List'
import { Row } from '../e/Row'
import { Section } from '../e/Section'
import { Spinner } from '../ui/Spinner'
import { Actions } from './Actions'
import { done as copy, missing } from './copy'
import { count, gb } from './format'
import { ended, hasResult, left } from './ended'
import { helpFor } from './help'

export function DoneView({ cluster, result, progress, onOpen, onWeekly, onAgain }: {
  cluster: string; result: CopyResult | null; progress: Progress | null
  onOpen: () => void; onWeekly: () => void; onAgain: () => void
}) {
  const { clusters } = useClusters()
  const helpEmail = clusters?.find((c) => c.id === cluster)?.help_email
  if (!result) return <div className="grid h-40 place-items-center"><Spinner size={20} /></div>
  if (progress?.state === 'failed' || !hasResult(result)) {
    const { title, text } = ended(progress ?? { state: 'done' } as Progress, result)
    return (
      <>
        <div className="flex flex-col gap-1.5 px-5" role="alert">
          <h2 className="flex items-start gap-2 text-xl font-semibold text-bad">
            <CircleAlert size={22} className="mt-0.5 shrink-0" />{title}</h2>
          <p className="text-md text-dim">{text}</p>
        </div>
        <Actions><EButton kind="primary" onClick={onAgain}>{copy.again}</EButton></Actions>
      </>
    )
  }
  const { busy, failed, gone, rows, more } = missing(result)
  const bad = result.mismatches > 0
  const { n, total, again } = left(result)
  return (
    <>
      <div className="flex flex-col gap-1.5 px-5">
        <h2 className={`flex items-start gap-2 text-xl font-semibold ${bad ? 'text-bad' : ''}`}>
          {n > 0 ? <CircleAlert size={22} className="mt-0.5 shrink-0" /> : <CircleCheck size={22} className="mt-0.5 shrink-0" />}
          {bad ? copy.mismatch(result.mismatches)
            : n > 0 ? copy.partial(result.copied_files, total)
              : copy.title(result.copied_files)}</h2>
        <p className="text-md text-dim">{bad ? copy.mismatchHelp(helpFor(helpEmail)) : copy.checked(result)}</p>
        {n > 0 && <p className="text-md font-semibold">
          {t(again ? 'clusters.backup.done.copyFirst' : 'clusters.backup.done.lookFirst')}</p>}
        {busy > 0 && <p className="text-md text-dim">{copy.busy(busy)}</p>}
        {failed > 0 && <p className="text-md text-dim">{copy.failed(failed)}</p>}
        {gone > 0 && <p className="text-md text-dim">{copy.gone(gone)}</p>}
        <p className="text-sm text-dim tabular-nums">{t('clusters.backup.done.summary', { count: count(result.copied_files), size: gb(result.bytes) })}</p>
      </div>
      <div className="pt-5"><List>
        {result.notes_path && <ItemRow icon={FileText} label={t('clusters.backup.done.notesRow')}
          sub={<span className="font-mono break-all">{result.notes_path.split('/').slice(-2).join('/')}</span>} />}
        <ItemRow icon={BellRing} label={copy.weekly} onPress={onWeekly} />
      </List></div>
      {n > 0 ? <Section title={t('clusters.backup.done.notCopied')}>
        {rows.map(([p, why]) => (
          <Row key={p} label={<span className="font-mono text-sm break-all">{p}</span>} sub={why} />
        ))}
        {more > 0 && <Row label={copy.more(more)} />}
      </Section> : null}
      <Actions>
        {again && <EButton kind="primary" onClick={onAgain}>{copy.again}</EButton>}
        {!bad && <EButton kind={again ? undefined : 'primary'} onClick={onOpen}>{copy.open}</EButton>}
      </Actions>
    </>
  )
}
