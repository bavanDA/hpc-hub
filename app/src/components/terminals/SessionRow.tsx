import { Folder } from 'lucide-react'
import { Fragment } from 'react'

import { t } from '../../i18n'
import { sessionKind, type TmuxSession } from '../../types/terminals'
import { openLink } from '../app/openLink'
import { useToast } from '../useToast'
import { PickBox } from './PickBox'
import { SessionMenu } from './SessionMenu'
import { folderText, sessionLines } from './sessionText'
import { openSession } from './tabs'
import { isDead, type Mark } from './workspace/marks'
import { LiveIcon } from './workspace/LiveIcon'
import { openKept } from './workspace/open'
import { RowSub } from './workspace/RowSub'
import type { DeadJob, KeptTab } from './workspace/types'
import { copyText } from './xterm'

/** mark: live, or how it stands when it isn't running (workspace/marks.ts); kept, job: what the cluster keeps about
 *  its tab, and the job it ran in. */
export function SessionRow({ cluster, s, nodes, homes, open, selected, onRefresh, mark = '', kept, job, pick }: {
  cluster: string; s: TmuxSession; nodes: Record<string, string> | null; homes?: string[]; open: boolean
  selected: boolean; onRefresh: () => void; mark?: Mark; kept?: KeptTab; job?: DeadJob
  pick?: { on: boolean; flip: () => void }  // while tabs are selected to close: a click selects it
}) {
  const toast = useToast()
  const { title, sub } = sessionLines(s, open, nodes)
  const dead = isDead(mark)
  // a dead session that isn't open here opens as its tab with no connection, its card saying what happened
  const show = () => (dead && kept && !open ? openKept(cluster, kept, job ?? {}) : openSession(cluster, s))
  const folder = folderText(s.path, homes)
  const code = s.remote.startsWith('code:')
  const remoteAction = () => {
    if (!code) return openLink(s.remote)
    copyText(s.remote.slice(5)).then(() =>
      toast(t('terminals.row.pairingCopied', { code: s.remote.slice(5) })))
  }
  return (
    <div onClick={pick ? pick.flip : show} title={s.path ? t('terminals.row.tipIn', { name: s.name, kind: s.kind, path: s.path }) : t('terminals.row.tip', { name: s.name, kind: s.kind })}
      className={`flex min-h-12 items-center gap-3 border-b border-line py-1.5 pr-1.5 pl-4 ${
        selected ? 'bg-selected' : 'hover:bg-hover active:bg-pressed'}`}>
      {pick && <PickBox label={t('terminals.many.pick', { title })} on={pick.on} />}
      <LiveIcon mark={mark} agent={s.agent} session={s.name} />
      <div className="min-w-0 flex-1">
        <div className={`break-words ${dead ? 'text-faint' : ''}`}>{title}</div>
        <div className="text-sm break-words text-dim">
          <RowSub mark={mark} kept={kept} job={job} what={sessionKind(s)} node={s.node} otherwise={sub} /></div>
        {folder && <div className="flex min-w-0 items-start gap-1 text-dim">
          <Folder size={13} className="mt-0.5 shrink-0" /><span className="min-w-0 font-mono text-xs break-words">
            {folder.split('/').map((part, i) => <Fragment key={i}>{i ? <>/<wbr /></> : ''}{part}</Fragment>)}</span>
        </div>}
      </div>
      {!pick && <SessionMenu target={{ cluster, name: s.name, kind: s.kind, node: s.node, title: s.title }} onChanged={onRefresh}
        remote={code || s.remote.startsWith('http') ? { label: code ? t('terminals.links.copyCode') : t('terminals.row.openInBrowser'), act: remoteAction } : undefined} />}
    </div>
  )
}
