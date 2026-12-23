import { CircleCheck } from 'lucide-react'
import { useEffect, useRef } from 'react'

import { t, tn } from '../../i18n'
import type { BackupPolicy, Plan, Progress } from '../../types/backup'
import { EButton } from '../e/EButton'
import { IconToggleRow } from '../e/IconToggleRow'
import { List } from '../e/List'
import { Note } from '../e/Note'
import { Row } from '../e/Row'
import { Meter } from '../ui/Meter'
import { Spinner } from '../ui/Spinner'
import { Actions } from './Actions'
import { risk, space as copy } from './copy'
import type { Options } from './flow'
import { gb, gbOf } from './format'
import { spaceFacts } from './plan'

export function SpaceView({ plan, policy, options, tried, progress, busy, onLeaveOut, onOptions, onTry, onCopy,
  onBack }: {
  plan: Plan | null; policy: BackupPolicy | null; options: Options; tried: string; progress: Progress | null
  busy: boolean; onLeaveOut: () => void; onOptions: (o: Partial<Options>) => void; onTry: () => void
  onCopy: () => void; onBack: () => void
}) {
  // the trial run starts by itself, once per plan; Try again only after it failed
  const asked = useRef<Plan | null>(null)
  const blocked = plan ? !plan.space.fits : true
  useEffect(() => {
    if (!plan || busy || blocked || tried === 'yes' || tried === 'running' || asked.current === plan) return
    asked.current = plan
    onTry()
  }, [plan, busy, blocked, tried, onTry])
  if (!plan) return <div className="grid h-40 place-items-center"><Spinner size={20} /></div>
  const f = spaceFacts(plan, policy)
  const s = f.s
  const ready = plan.exact && tried === 'yes'
  const trying = tried === 'running'
  const waiting = plan.busy_count ?? plan.busy?.length ?? 0
  const shared = f.dest?.shared_with ?? 0
  return (
    <>
      <List>
        <Row label={t('clusters.backup.space.thisCopy')}
          value={plan.exact ? gb(plan.bytes) : t('clusters.backup.space.aboutSize', { size: gb(plan.bytes) })} />
        {s.quota_gb > 0
          ? <div className="border-b border-line px-5 py-2.5">
              <div className="flex min-h-7 items-center gap-3">
                <span className="flex-1">{t('clusters.backup.space.projectAfter')}</span>
                <span className="font-medium tabular-nums">{t('clusters.backup.space.ofQuota', { after: gbOf(s.after_gb), quota: gbOf(s.quota_gb) })}</span>
              </div>
              <Meter value={s.after_gb / s.quota_gb} label={t('clusters.backup.space.projectAfterCopy')} className="my-1.5" />
              <p className="text-sm text-dim tabular-nums">{shared > 1
                ? tn('clusters.backup.space.fullShared', shared, { pct: s.pct_after })
                : t('clusters.backup.space.full', { pct: s.pct_after })}</p>
            </div>
          : <Row label={t('clusters.backup.space.projectAfter')} value={gbOf(s.after_gb)} />}
        <Row label={t('clusters.backup.space.goesTo')} sub={<span className="font-mono break-all">{plan.dest}</span>} />
      </List>
      {plan.unseen ? <Note>{risk.unseen(plan.unseen)}</Note> : null}
      {(plan.scan_unread ?? 0) > 0 && <Note>{risk.unread(plan.scan_unread!)}</Note>}
      {f.warn && <Note>{s.warn}</Note>}
      {f.blocked && <Note bad action={<EButton onClick={onLeaveOut} disabled={busy}>{copy.leaveBiggest}</EButton>}>
        {s.warn}</Note>}
      {f.tooManyFiles && <Note>{copy.files(f.adds, s.file_limit, s.files_after - f.adds)}</Note>}
      {f.offerHome && <div className="pt-5"><List>
        <IconToggleRow label={copy.homeCode} sub={copy.homeCodeHint} checked={options.codeToHome} disabled={busy}
          onChange={(codeToHome) => onOptions({ codeToHome })} />
      </List></div>}

      {ready ? (
        <div className="flex flex-col gap-1 px-5 pt-5">
          <p className="flex items-center gap-2 font-semibold"><CircleCheck size={18} className="shrink-0" />
            {copy.ready(plan.files, gb(plan.bytes))}</p>
          <p className="text-sm text-dim">{copy.replaced(plan.will_replace ?? 0)}</p>
          {(plan.first_time ?? 0) > 0 && <p className="text-sm text-dim">{copy.firstTime(plan.first_time!)}</p>}
          {waiting > 0 && <p className="text-sm text-dim">{copy.busy(waiting)}</p>}
          {(plan.unread_count ?? 0) > 0 && <p className="text-sm text-dim">{copy.unread(plan.unread_count!)}</p>}
          {(plan.gone_count ?? 0) > 0 && <p className="text-sm text-dim">{copy.gone(plan.gone_count!)}</p>}
        </div>
      ) : trying ? (
        <p className="flex items-center gap-2 px-5 pt-5 text-dim"><Spinner />{progress?.detail || copy.trying}</p>
      ) : null}

      <Actions>
        <EButton onClick={onBack}>{copy.back}</EButton>
        {ready || trying || f.blocked
          ? <EButton kind="primary" disabled={!ready || busy || f.blocked} onClick={onCopy}>{copy.copy(gb(plan.bytes))}
            </EButton>
          : <EButton kind="primary" disabled={busy} onClick={onTry}>{copy.retry}</EButton>}
      </Actions>
    </>
  )
}
