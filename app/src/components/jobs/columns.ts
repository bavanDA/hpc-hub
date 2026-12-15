import type { TextKey } from '../../i18n'
import type { SortKey } from './format'

/** title: the key of its heading's text. Which columns show is the Columns list's choice alone (shownColumns.ts):
 * until 2026-12-14 the narrower columns also went under a container width, and a ticked column stayed unseen in a
 * window of ordinary size ("there is hour (su) in columns of jobs that can be added or deleted, but I don't see
 * that column"); the table scrolls sideways instead. */
export type Column = { key: SortKey; title: TextKey; right?: boolean; grow?: boolean }
export type Sort = { key: SortKey; desc: boolean }

export const NUMBERS = new Set<SortKey>(['id', 'time', 'res', 'su'])  // tabular figures here only: they widen hyphens

export const COLUMNS: Column[] = [
  { key: 'id', title: 'clusters.jobs.columns.id' },
  { key: 'name', title: 'clusters.jobs.columns.name', grow: true },
  { key: 'user', title: 'clusters.jobs.columns.user' },
  { key: 'state', title: 'clusters.jobs.columns.state' },
  { key: 'time', title: 'clusters.jobs.columns.time' },
  { key: 'res', title: 'clusters.jobs.columns.res', right: true },
  { key: 'su', title: 'clusters.jobs.columns.su', right: true },
  { key: 'where', title: 'clusters.jobs.columns.where' },
]
