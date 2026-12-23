import { t } from '../../i18n'
import type { Summary } from '../../types/backup'
import { Note } from '../e/Note'
import { Row } from '../e/Row'
import { Section } from '../e/Section'
import { risk } from './copy'
import { FolderLine } from './FolderLine'
import { count, gb } from './format'
import { groupsOf } from './plan'

const SHOWN = 20  // names in the list

export function RiskView({ s, name }: { s: Summary; name: string }) {
  const folders = s.folders.filter((f) => f.at_risk_files > 0).length
  const full = s.purge.sooner_when_full_pct && s.scratch_fill_pct >= s.purge.sooner_when_full_pct - 10
  const unread = s.unread_count ?? 0
  const names = (s.unread ?? []).slice(0, SHOWN)
  return (
    <>
      <div className="px-5">
        <h2 className="text-xl font-semibold">{risk.headline(s.at_risk_files, s.horizon_days, s.partial)}</h2>
        <p className="mt-1 text-md text-dim">{s.at_risk_files > 0 ? risk.sub(s.at_risk_bytes, folders, s.soonest_days)
          : risk.nothing(s.partial, unread, s.horizon_days)}</p>
      </div>
      {full ? <Note>{risk.full(s.scratch_fill_pct, name, s.purge.days)}</Note> : null}
      {s.partial && s.at_risk_files > 0 && <Note>{risk.unseen(s.unseen || 'stopped')}</Note>}
      {unread > 0 && <Note>{risk.unread(unread)}</Note>}
      {groupsOf(s).map((g) => (
        <Section key={g.title} title={t('clusters.backup.risk.groupTitle', { group: g.title, count: count(g.files), size: gb(g.bytes) })}>
          {g.folders.map((f) => <FolderLine key={f.path} f={f} />)}
        </Section>
      ))}
      {names.length > 0 && <Section title={t('clusters.backup.risk.unreadTitle')}>
        {names.map(([p, why]) => (
          <Row key={p} label={<span className="font-mono text-sm break-all">{p}</span>} sub={risk.whyUnread(why)} />
        ))}
        {unread > names.length && <Row label={t('clusters.backup.risk.unreadMore', { count: count(unread - names.length) })} />}
      </Section>}
    </>
  )
}
