import {
  Bot, FileCode2, FileText, FolderOpen, Gauge, LayoutGrid, ListChecks, Network, Server, SquareTerminal, type LucideIcon,
} from 'lucide-react'

import { t, type TextKey } from '../../i18n'
import type { Experiments } from './types'

/** The pages in the sidebar. The rest are older names that now open a tab of one of them (App.tsx MOVED). */
export type Page = 'clusters' | 'projects' | 'terminals' | 'code' | 'agents' | 'backup' | 'latex' | 'jobs' | 'usage' |
  'files' |
  'permissions' | 'skills' | 'schedules' | 'globus' | 'several'

/** title: its name, looked up in the text file each time it is read (when drawn), never kept from the start.
 *  experiment: shown only while that experimental part is on in Settings. */
export type Item = { page: Page; readonly title: string; icon: LucideIcon; experiment?: keyof Experiments }

const item = (page: Page, name: TextKey, icon: LucideIcon, experiment?: keyof Experiments): Item =>
  ({ page, icon, ...(experiment ? { experiment } : {}), get title() { return t(name) } })

/** [the group's name, its items]; the name too is looked up each time it is read. */
const group = (name: TextKey, items: Item[]): [string, Item[]] =>
  Object.defineProperty([name, items], 0, { get: () => t(name), enumerable: true }) as [string, Item[]]

export const HOME: Item = item('clusters', 'app.sidebar.pages.clusters', Server)

export const GROUPS: [string, Item[]][] = [
  group('app.sidebar.groups.work', [
    item('projects', 'app.sidebar.pages.projects', LayoutGrid),
    item('terminals', 'app.sidebar.pages.terminals', SquareTerminal),
    item('agents', 'app.sidebar.pages.agents', Bot),
    item('latex', 'app.sidebar.pages.papers', FileText, 'papers'),
  ]),
  group('app.sidebar.groups.data', [
    item('files', 'app.sidebar.pages.files', FolderOpen),
    item('code', 'app.sidebar.pages.code', FileCode2),
  ]),
  group('app.sidebar.groups.cluster', [
    item('jobs', 'app.sidebar.pages.jobs', ListChecks),
    item('usage', 'app.sidebar.pages.usage', Gauge),
    item('several', 'app.sidebar.pages.several', Network, 'several'),
  ]),
]
