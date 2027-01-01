// "Run on several clusters" (a project's menu, the Agents page): a Claude chat in the project's folder on its
// cluster, with hpchub and its skill put there first (multirun.start). The chat then asks you which jobs, and in
// which order the clusters go.
import { t } from '../../i18n'
import type { Go } from '../../nav'
import { call, type CallError } from '../../rpc'
import type { Started } from '../../types/tools'
import { installAgent, whenConnected } from '../tools/run'
import type { ToastOptions } from '../useToast'

export type RunProject = { cluster: string; cluster_name: string; path: string; name: string }
type Toast = (text: string, options?: ToastOptions) => void

export async function startRun(p: RunProject, go: Go, toast: Toast) {
  toast(t('multirun.start.starting', { project: p.name }))
  try {
    await whenConnected(p.cluster, p.cluster_name || p.cluster)
    const c = await call<Started>('multirun.start', { cluster: p.cluster, folder: p.path })
    ;(await import('../terminals/tabs')).openTmux(p.cluster, c)
    go('terminals')
  } catch (e) {
    const err = e as CallError
    if (err.kind === 'not-installed') {
      toast(`${err.message}.`, { stay: true, report: false,
        action: { label: t('multirun.start.install'), run: () => installAgent(p.cluster, 'claude', 'Claude') } })
    } else toast(err.message, { kind: 'error' })
  }
}
