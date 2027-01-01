import { ClipboardCopy, Copy, EllipsisVertical, FileText, Folder, GitBranch, Network, Pencil, Trash2 } from 'lucide-react'

import { t } from '../../i18n'
import type { Project } from '../../types/projects'
import { useClusters } from '../clusters/store'
import { hasSeveralClusters } from '../multirun/picks'
import { useSeveral } from '../multirun/switch'
import { EButton } from '../e/EButton'
import { StatusDot } from '../e/StatusDot'
import { COLUMNS, type Column } from './columns'
import { clusterOf, openedText } from './format'
import type { Live } from './live'
import { Menu } from './Menu'
import type { RowActions } from './ProjectTable'

export function ProjectRow({ p, live, act }: { p: Project; live: Live; act: RowActions }) {
  const known = Boolean(p.cluster_name)
  const running = live.running(p)
  const git = live.git(p)
  const Icon = p.main_tex ? FileText : Folder
  const cell = (c: Column) => {
    switch (c.key) {
      case 'name': return (
        <div className="min-w-0 py-2">
          <div className="flex items-center gap-2.5 font-medium">
            <Icon size={18} className="shrink-0 text-dim" />
            <span className="min-w-0 [overflow-wrap:anywhere]">{p.name}</span>
          </div>
          {/* cut at the start when narrow: the end names the folder */}
          <div className="truncate pl-[28px] text-left text-sm text-dim [direction:rtl]" title={p.path}>
            <bdi>{p.path}</bdi></div>
        </div>)
      case 'cluster': return known ? clusterOf(p)
        : <span className="text-dim" title={t('app.projects.row.notSetUpTip', { cluster: p.cluster })}>
          {t('app.projects.row.notSetUp')}</span>
      case 'group': return p.group || <span className="text-dim">{t('app.projects.yours')}</span>
      case 'opened': return openedText(p.opened)
      case 'running': return running > 0 &&
        <span className="flex items-center gap-2"><StatusDot tone="on" />{t('app.projects.row.running', { n: running })}</span>
      case 'git': return git && (
        <span className="flex items-center gap-1.5 text-sm text-dim">
          <GitBranch size={14} className="shrink-0" />
          <span className="max-w-[140px] truncate" title={git.branch}>{git.branch}</span>
          {git.changed > 0 && <span className="shrink-0">· {t('app.projects.row.changed', { n: git.changed })}</span>}
        </span>)
    }
  }
  const { clusters } = useClusters()
  const canTurbo = useSeveral() && hasSeveralClusters(clusters)
  return (
    <tr className="border-b border-line hover:bg-hover">
      {COLUMNS.map((c, i) => (
        <td key={c.key} className={`px-3 ${i ? 'whitespace-nowrap' : 'max-w-0 min-w-[180px]'} ${c.hide ?? ''}`}>
          {cell(c)}</td>
      ))}
      <td className="pr-1 pl-2">
        <div className="flex items-center justify-end gap-1">
          {known && <EButton small onClick={() => act.show(p)}>{t('common.open')}</EButton>}
          {known && <EButton small icon={Copy} aria-label={t('app.projects.row.copy')} title={t('app.projects.row.copy')}
            className="@max-[1160px]:px-2" onClick={() => act.copy(p)}>
            <span className="@max-[1160px]:hidden">{t('app.projects.row.copy')}</span></EButton>}
          <Menu label={t('app.projects.row.more', { name: p.name })} className="grid size-9 place-items-center rounded-md text-dim
            hover:bg-hover hover:text-text" trigger={<EllipsisVertical size={18} />}
            groups={[[
              { label: t('common.edit'), icon: Pencil, onClick: () => act.edit(p) },
              { label: t('app.projects.row.copyPath'), icon: ClipboardCopy, onClick: () => act.copyPath(p) },
            ], known && canTurbo ? [{ label: t('multirun.start.menu'), icon: Network, onClick: () => act.several(p) }] : [],
            [{ label: t('app.projects.row.remove'), icon: Trash2, danger: true, onClick: () => act.remove(p) }]]} />
        </div>
      </td>
    </tr>
  )
}
