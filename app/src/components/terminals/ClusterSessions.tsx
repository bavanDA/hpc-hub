import { ChevronDown, MoreVertical } from 'lucide-react'

import { t } from '../../i18n'
import { shortName } from '../clusters/loginCopy'
import { Menu, type MenuItem } from '../projects/Menu'
import type { Listed, Live } from './data'
import { useFolded } from './folded'
import { ListNote } from './ListNote'
import { PickBox } from './PickBox'
import type { RowData } from './rows'
import { SessionRow } from './SessionRow'
import { SameTag } from './workspace/Notes'
import { useStore } from './workspace/store'

/** picked: while tabs are selected to close, the keys selected; null otherwise. menu: closing several of this list. */
export function ClusterSessions({ cluster, listed, rows, current, onRefresh, picked, onPick, menu }: {
  cluster: Live; listed?: Listed; rows: RowData[]; current: string | null; onRefresh: () => void
  picked: Set<string> | null; onPick: (keys: string[], on: boolean) => void; menu: MenuItem[][]
}) {
  const listing = listed?.listing
  const jobs = useStore().spaces[cluster.id]?.jobs
  const [folded, fold] = useFolded(cluster.id)
  const name = shortName(cluster)
  const tip = listing?.host ? t('terminals.sessions.tip', { host: listing.host }) : undefined
  const all = rows.length > 0 && rows.every((r) => picked?.has(r.key))
  return (
    <div className="mb-2">
      <div className="flex items-center gap-1 border-b border-line pt-2.5 pr-1.5 pl-2">
        {picked && rows.length > 0 && <span className="pl-2" onClick={() => onPick(rows.map((r) => r.key), !all)}>
          <PickBox on={all} label={t('terminals.many.pickAll', { name })} /></span>}
        <h3 title={tip} className="min-w-0 flex-1">
          <button type="button" onClick={fold} aria-expanded={!folded}
            aria-label={t(folded ? 'terminals.many.unfold' : 'terminals.many.fold', { name })}
            className="flex min-h-9 w-full items-center gap-1.5 rounded-md px-2 text-left text-xs font-semibold
              tracking-wide text-dim uppercase hover:bg-hover active:bg-pressed">
            <ChevronDown size={14} className={`shrink-0 transition-transform ${folded ? '-rotate-90' : ''}`} />
            <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-0.5 py-1">
              <span>{name}</span>
              {folded && rows.length > 0 && <span className="rounded-full bg-inset px-2 py-0.5 tabular-nums">{rows.length}</span>}
              <SameTag cluster={cluster.id} />
            </span>
          </button>
        </h3>
        {!picked && rows.length > 0 && <Menu groups={menu} label={t('terminals.many.moreOf', { name })}
          trigger={<MoreVertical size={16} />} className="grid size-9 shrink-0 place-items-center rounded-md text-dim
            hover:bg-hover hover:text-text active:bg-pressed" />}
      </div>
      {!folded && <>
        {!listing && listed?.error && <ListNote>{listed.error}</ListNote>}
        {!listing && !listed?.error && !rows.length && <ListNote>{t('common.loading')}</ListNote>}
        {listing && !listing.has_tmux && !rows.length && <ListNote>{t('terminals.sessions.noTmux')}</ListNote>}
        {listing && listing.has_tmux && !rows.length && <ListNote>{t('terminals.sessions.none')}</ListNote>}
        {rows.map(({ key, s, tab, kept, mark }) => (
          <SessionRow key={s.name} cluster={cluster.id} s={s} nodes={listing?.nodes ?? null} homes={listing?.homes}
            open={!!tab} selected={!picked && current === key} onRefresh={onRefresh} mark={mark} kept={kept}
            job={kept ? jobs?.[kept.job] : undefined}
            pick={picked ? { on: picked.has(key), flip: () => onPick([key], !picked.has(key)) } : undefined} />
        ))}
      </>}
    </div>
  )
}
