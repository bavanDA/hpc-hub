import { BellRing, CircleAlert, CircleCheck, FileText } from 'lucide-react'

import { t } from '../../i18n'
import type { CopyEnd } from '../../types/backup'
import { useClusters } from '../clusters/store'
import { EButton } from '../e/EButton'
import { ItemRow } from '../e/ItemRow'
import { List } from '../e/List'
import { Row } from '../e/Row'
import { Section } from '../e/Section'
import { Spinner } from '../ui/Spinner'
import { Actions } from './Actions'
import { done as copy, missing } from './copy'
import { count, gb, time } from './format'
import { ended, hasResult, left, notSeen } from './ended'
import { helpFor } from './help'

const SHOWN = 20  // names in the list

export function DoneView({ cluster, end, onOpen, onWeekly, onAgain, onCheck }: {
  cluster: string; end: CopyEnd | null; onOpen: () => void; onWeekly: () => void; onAgain: () => void
  onCheck: () => void
}) {
  const { clusters } = useClusters()
  const helpEmail = clusters?.find((c) => c.id === cluster)?.help_email
  if (!end) return <div className="grid h-40 place-items-center"><Spinner size={20} /></div>
  const { result, progress } = end
  const at = time(end.ended || end.started)
  const when = at && <p className="text-md text-dim">
    {t(end.ended ? 'clusters.backup.done.when' : 'clusters.backup.done.whenStarted', { when: at })}</p>
  if (progress.state === 'failed' || progress.state === 'cancelled' || !hasResult(result)) {
    const { title, why } = ended(progress, result)
    const lost = progress.again === false
    return (
      <>
        <div className="flex flex-col gap-1.5 px-5" role="alert">
          <h2 className="flex items-start gap-2 text-xl font-semibold text-bad">
            <CircleAlert size={22} className="mt-0.5 shrink-0" />{title}</h2>
          <p className="text-md font-semibold">
            {t(lost ? 'clusters.backup.done.lookProject' : 'clusters.backup.done.copyFirst')}</p>
          {why && <p className="text-md [overflow-wrap:anywhere] text-dim">{why}</p>}
          {!lost && <p className="text-md text-dim">{t('clusters.backup.done.copyNext')}</p>}
          {when}
        </div>
        <Actions><EButton kind="primary" onClick={lost ? onCheck : onAgain}>{lost ? copy.newCheck : copy.again}</EButton></Actions>
      </>
    )
  }
  const { busy, failed, gone, rows, more } = missing(result)
  const { n, total, again, wrong } = left(result)
  const unread = result.unread_count ?? 0
  const { why, first, check } = notSeen(result)
  const whole = !why && unread === 0 && result.copied_files > 0  // only then is it said to be done
  const differ = wrong - failed  // an older job didn't tell these two apart
  const hidden = more + Math.max(0, rows.length - SHOWN)
  const actions = (
    <Actions>
      {again && <EButton kind="primary" onClick={onAgain}>{copy.again}</EButton>}
      {check && <EButton kind={again ? undefined : 'primary'} onClick={onCheck}>{copy.newCheck}</EButton>}
      <EButton kind={again || check ? undefined : 'primary'} onClick={onOpen}>{copy.open}</EButton>
    </Actions>
  )
  return (
    <>
      <div className="flex flex-col gap-1.5 px-5">
        <h2 className={`flex items-start gap-2 text-xl font-semibold ${wrong > 0 ? 'text-bad' : ''}`}>
          {n > 0 || !whole ? <CircleAlert size={22} className="mt-0.5 shrink-0" /> : <CircleCheck size={22} className="mt-0.5 shrink-0" />}
          {n > 0 ? copy.partial(result.copied_files, total)
            : whole ? copy.title(result.copied_files) : copy.some(result.copied_files)}</h2>
        {why && n === 0 && <p className="text-md font-semibold">{first}</p>}
        {why && <p className="text-md text-dim">{why}</p>}
        {unread > 0 && <p className="text-md text-dim">{copy.unread(unread)}</p>}
        {n > 0
          ? <p className="text-md font-semibold">
              {t(again ? 'clusters.backup.done.copyFirst' : 'clusters.backup.done.lookFirst')}</p>
          : result.copied_files > 0 && <p className="text-md text-dim">{copy.checked(result)}</p>}
        {again && <p className="text-md text-dim">{t('clusters.backup.done.copyNext')}</p>}
        {busy > 0 && <p className="text-md text-dim">{copy.busy(busy)}</p>}
        {failed > 0 && <p className="text-md text-dim">{copy.failed(failed)}</p>}
        {differ > 0 && <p className="text-md text-dim">{copy.mismatch(differ)}</p>}
        {wrong > 0 && <p className="text-md text-dim">{copy.mismatchHelp(helpFor(helpEmail))}</p>}
        {gone > 0 && <p className="text-md text-dim">{copy.gone(gone)}</p>}
        {when}
        <p className="text-sm text-dim tabular-nums">{t('clusters.backup.done.summary', { count: count(result.copied_files), size: gb(result.bytes) })}</p>
      </div>
      {n > 0 && actions /* above the list */}
      <div className="pt-5"><List>
        {result.notes_path && <ItemRow icon={FileText} label={t('clusters.backup.done.notesRow')}
          sub={<span className="font-mono break-all">{result.notes_path.split('/').slice(-2).join('/')}</span>} />}
        <ItemRow icon={BellRing} label={copy.weekly} onPress={onWeekly} />
      </List></div>
      {rows.length + hidden > 0 ? <Section title={t('clusters.backup.done.notCopied')}>
        {rows.slice(0, SHOWN).map(([p, why]) => (
          <Row key={p} label={<span className="font-mono text-sm break-all">{p}</span>} sub={why} />
        ))}
        {hidden > 0 && <Row label={copy.more(hidden)} />}
      </Section> : null}
      {n === 0 && actions}
    </>
  )
}
