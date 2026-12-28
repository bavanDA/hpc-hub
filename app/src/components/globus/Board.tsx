import { ArrowLeft, ArrowRight, Settings } from 'lucide-react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { GlobusCluster, GlobusStatus, Task } from '../../types/globus'
import { shortName } from '../clusters/loginCopy'
import { join } from '../files/format'
import { askTaken, type There } from '../files/taken'
import { Button } from '../ui/Button'
import { IconButton } from '../ui/IconButton'
import { useToast } from '../useToast'
import { Pane } from './Pane'
import { Transfers } from './Transfers'
import type { Pane as PaneState } from './usePane'

export function Board({ status, left, right, tasks, tasksError, loadTasks, check, onSettings, onChoose, onConsent }: {
  status: GlobusStatus; left: PaneState; right: PaneState; tasks: Task[] | null; tasksError: string
  loadTasks: () => void; check: () => void; onSettings: () => void; onChoose: (c: GlobusCluster) => void
  onConsent: (cluster: string) => void
}) {
  const toast = useToast()

  const transfer = (src: PaneState, dst: PaneState) => {
    const it = src.selected
    if (!it) return
    if (!dst.path) { toast(t('clusters.globus.board.openFolderFirst')); return }
    const send = (exists: string) => call<{ task_id: string }>('globus.transfer', { src_cluster: src.cluster,
      src_path: join(src.path, it.name), dst_cluster: dst.cluster, dst_path: join(dst.path, it.name),
      recursive: it.is_dir, exists })
    call<There[]>('globus.taken', { cluster: dst.cluster, folder: dst.path, names: [it.name] }).then(askTaken)
      .then(async (got) => {
        if (!got) return  // closed without an answer
        const { task_id } = await send(got.answers[it.name] ?? '')
        if (!task_id) { toast(t('code.files.taken.skippedAll')); return }
        toast(t('clusters.globus.board.sent', { name: it.name })); loadTasks()
      })
      .catch((e: Error) => { toast(t('clusters.globus.board.transferFailed', { error: e.message })); check() })
  }

  const cancel = (id: string) => call('globus.cancel', { task_id: id })
    .then(() => toast(t('clusters.globus.board.transferCancelled')))
    .catch((e: Error) => toast(t('clusters.globus.board.cancelFailed', { error: e.message })))
    .finally(loadTasks)

  const startPersonal = async (c: GlobusCluster) => {
    toast(t('clusters.globus.board.starting', { cluster: c.name }))
    try {
      await call('globus.start_personal', { cluster: c.id })
      toast(t('clusters.globus.board.running', { cluster: c.name }))
    } catch (e) {
      toast(t('clusters.globus.board.couldNotStart', { error: (e as Error).message }))
    }
  }

  return (
    <div className="flex h-full min-h-[560px] flex-col gap-3 px-4 py-4 [color-scheme:light_dark]">
      <div className="flex items-center gap-2 pl-1">
        <p className="flex-1 text-sm text-dim">{t('clusters.globus.board.closeWhileCopying')}</p>
        <IconButton icon={Settings} label={t('clusters.globus.board.settings')} size={16} onClick={onSettings} />
      </div>
      <div className="flex min-h-[340px] flex-1 gap-3">
        <Pane pane={left} clusters={status.clusters} onChoose={onChoose} onStart={startPersonal}
          onConsent={onConsent} />
        <div className="flex shrink-0 flex-col items-center justify-center gap-2">
          <Button kind={left.selected ? 'primary' : 'secondary'} disabled={!left.selected}
            title={t('clusters.globus.board.sendSelected')} onClick={() => transfer(left, right)}>
            {t('clusters.globus.board.transfer')}<ArrowRight size={16} /></Button>
          <Button kind={right.selected ? 'primary' : 'secondary'} disabled={!right.selected}
            title={t('clusters.globus.board.sendSelected')} onClick={() => transfer(right, left)}>
            <ArrowLeft size={16} />{t('clusters.globus.board.transfer')}</Button>
        </div>
        <Pane pane={right} clusters={status.clusters} onChoose={onChoose} onStart={startPersonal}
          onConsent={onConsent} />
      </div>
      <Transfers tasks={tasks} error={tasksError} onRefresh={loadTasks} onCancel={cancel}
        names={Object.fromEntries(status.clusters.filter((c) => c.collection_name)
          .map((c) => [c.collection_name, shortName(c)]))} />
    </div>
  )
}
