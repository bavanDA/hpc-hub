import { monthDay, t } from '../../i18n'
import { cores, memoryGb } from '../../types/clusters'
import type { Compute, ScheduleStatus } from '../../types/schedules'
import { gpuAmount } from '../clusters/gpus'

const two = (n: number) => String(n).padStart(2, '0')
const stamp = (d: Date) => `${monthDay(d)} ${two(d.getHours())}:${two(d.getMinutes())}`

/** 2026-10-20T02:00:00 (cluster time, as Slurm says it) -> Oct 20 02:00 */
function slurmWhen(text: string): string {
  const m = /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)/.exec(text)
  return m ? `${monthDay(new Date(parseInt(m[1], 10), parseInt(m[2], 10) - 1, parseInt(m[3], 10)))} ${m[4]}:${m[5]}`
    : text
}

/** Seconds since 1970 -> Oct 20 02:00 on this computer's clock. */
export const localWhen = (seconds: number) => stamp(new Date(seconds * 1000))

export type Kind = 'ok' | 'warn' | 'dim'

export function status(st: ScheduleStatus): { kind: Kind; label: string; note: string } {
  if (st.state === 'RUNNING') return { kind: 'ok', label: t('terminals.schedules.status.running'), note: t('terminals.schedules.status.runningNow') }
  if (!st.enabled) return { kind: 'dim', label: t('terminals.schedules.status.paused'), note: '' }
  if (st.state === 'PENDING') return { kind: 'dim', label: t('terminals.schedules.status.waiting'), note: t('terminals.schedules.status.next', { when: slurmWhen(st.start) }) }
  return { kind: 'warn', label: t('terminals.schedules.status.notQueued'), note: t('terminals.schedules.status.notQueuedNote') }
}

/** Why a schedule an older HPC Hub saved still has its old script. */
export const notRenewed = (error: string) => t('terminals.schedules.status.notRenewed', { error: error.replace(/\.$/, '') })

export function computeText(c: Compute): string {
  return [c.cpus ? cores(c.cpus) : '', c.mem_gb ? memoryGb(c.mem_gb) : '',
    c.gpus ? gpuAmount(c.gpus, c.gpu_type) : ''].filter(Boolean).join(' · ')
}

// the backup agent's weekly check is edited on the Backup page, not here
export const isBackupCheck = (st: ScheduleStatus) => st.runner === 'backup' || st.name === 'backup-check'
