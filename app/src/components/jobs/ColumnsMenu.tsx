import { Columns3 } from 'lucide-react'

import { t } from '../../i18n'
import { COLUMNS } from './columns'
import type { SortKey } from './format'
import { PickMenu } from '../ui/PickMenu'
import { ALWAYS } from './shownColumns'

/** Columns, in the Jobs filter bar: a tick box per column the view can show, the hidden ones unticked. The name's
 * box is ticked and cannot be changed: a row with no name is nothing to look at. (2026-12-12: "we should be able to
 * control what columns are shown, like checkbox") The User column is only in the views that list other people's
 * jobs (JobTable), so My jobs offers no box for it: a box that changes nothing is a puzzle (2026-12-12, tried). */
export function ColumnsMenu({ hidden, showUser, onToggle }: {
  hidden: Set<SortKey>; showUser: boolean; onToggle: (key: SortKey) => void
}) {
  const items = COLUMNS.filter((c) => c.key !== 'user' || showUser)
    .map((c) => ({ key: c.key, title: t(c.title), always: c.key === ALWAYS }))
  return <PickMenu icon={Columns3} label={t('clusters.jobs.page.columns')} note={t('clusters.jobs.page.columnsNote')}
    items={items} hidden={hidden} onToggle={(key) => onToggle(key as SortKey)} />
}
