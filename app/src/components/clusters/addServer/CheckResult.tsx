import { t } from '../../../i18n'
import type { ServerCheck } from '../../../types/clusters'
import { TONE } from '../keyTone'
import { machineLine } from '../server'

/** What Check found: signed in, with the machine ("Ubuntu 24.04 · 32 cores, 125 GB · 2 × A100 · no Slurm"), or why
 *  not, as the backend says it. */
export function CheckResult({ check }: { check: ServerCheck }) {
  const kind = check.ok ? 'ok' : check.kind === 'wait' || check.reason === 'not_yet' ? 'wait' : 'error'
  const Icon = TONE[kind][1]
  const look = kind === 'ok' ? '' : kind === 'wait' ? 'text-warn' : 'font-semibold text-bad'
  const text = check.ok ? `${t('clusters.addServer.signedIn')} ${machineLine(check.machine, check.slurm, true)}`
    : check.text || (check.reason === 'not_yet' ? t('clusters.addServer.notTaken') : '')
  return (
    <div role="status" className={`flex gap-2.5 text-sm ${look}`}>
      <Icon size={16} className={`mt-[2px] shrink-0 ${check.ok ? 'text-ok' : ''}`} /><span>{text}</span>
    </div>
  )
}
