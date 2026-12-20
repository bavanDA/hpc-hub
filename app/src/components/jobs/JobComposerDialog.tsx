import { ChevronDown, Copy, FileCode2, FolderOpen, Send } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { Cluster, Profile } from '../../types/clusters'
import { copyText } from '../app/clipboard'
import { gpuName } from '../clusters/gpus'
import { shortName } from '../clusters/loginCopy'
import { askedKey, useLimits } from '../clusters/node/useLimits'
import { priorityName } from '../clusters/priority'
import { human } from '../clusters/time'
import { useGpus } from '../clusters/useGpus'
import { EButton } from '../e/EButton'
import { EDialog } from '../e/EDialog'
import { BOX } from '../e/styles'
import { FolderPicker } from '../projects/FolderPicker'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import {
  buildJobScript, formatWalltime, isValidScriptName, joinRemotePath, parseWalltime, syncScriptHeader,
  type JobSpec,
} from './jobScript'

const INPUT = `h-9 text-sm ${BOX}`
const SELECT = `h-9 text-sm ${BOX}`
const LABEL = 'mb-1 block text-xs font-medium text-dim'

function initialSpec(c: Cluster): JobSpec {
  const p = c.profile
  const wt = parseWalltime(p.time || '01:00:00')
  return {
    jobName: 'job',
    account: p.account ?? '',
    qos: p.qos ?? '',
    partition: p.partition ?? '',
    hours: wt.hours,
    minutes: wt.minutes,
    cpus: Math.max(1, p.cpus || 1),
    memGb: Math.max(1, p.mem_gb || 4),
    nodes: 1,
    gpus: p.gpus ?? 0,
    gpuType: p.gpu_type ?? '',
    output: '%x.%j.out',
    error: '%x.%j.err',
    mailUser: '',
    mailType: 'END,FAIL',
    extra: p.extra_args ?? '',
  }
}

const MAIL_TYPES = () => [
  ['END,FAIL', t('clusters.jobs.composer.mailEndFail')],
  ['BEGIN,END,FAIL', t('clusters.jobs.composer.mailAllEvents')],
  ['FAIL', t('clusters.jobs.composer.mailFailOnly')],
  ['ALL', t('clusters.jobs.composer.mailAll')],
  ['NONE', t('clusters.jobs.composer.mailNone')],
] as const

export function JobComposerDialog({ cluster, onClose, onSubmitted }: {
  cluster: Cluster
  onClose: () => void
  onSubmitted: (jobId: string, path: string) => void
}) {
  const toast = useToast()
  const [folder, setFolder] = useState('~')
  const [scriptName, setScriptName] = useState('job.sh')
  const [spec, setSpec] = useState<JobSpec>(() => initialSpec(cluster))
  const [script, setScript] = useState<string>(() => buildJobScript(initialSpec(cluster)))
  const [advanced, setAdvanced] = useState(false)
  const [pickingFolder, setPickingFolder] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const seededDefaults = useRef(false)

  const profileForLimits = useMemo<Profile>(() => ({
    cpus: spec.cpus,
    mem_gb: spec.memGb,
    time: formatWalltime(spec.hours, spec.minutes),
    partition: spec.partition,
    account: spec.account,
    qos: spec.qos,
    gpus: spec.gpus,
    gpu_type: spec.gpuType,
  }), [spec.cpus, spec.memGb, spec.hours, spec.minutes, spec.partition, spec.account, spec.qos, spec.gpus, spec.gpuType])

  const limits = useLimits(cluster.id, profileForLimits)
  const { gpus } = useGpus(cluster.id)

  const updateSpec = (patch: Partial<JobSpec>) => {
    setError('')
    setSpec((prev) => {
      const next = { ...prev, ...patch }
      setScript((cur) => syncScriptHeader(cur, next))
      return next
    })
  }

  // Once cluster queue defaults arrive, fill any still-empty account/qos/partition cleanly once.
  useEffect(() => {
    if (!limits?.known || seededDefaults.current) return
    seededDefaults.current = true
    const patch: Partial<JobSpec> = {}
    if (!spec.account && limits.default_account) patch.account = limits.default_account
    if (!spec.qos && limits.default_qos) patch.qos = limits.default_qos
    if (!spec.partition && limits.default_partition) patch.partition = limits.default_partition
    if (Object.keys(patch).length) updateSpec(patch)
  }, [limits]) // eslint-disable-line react-hooks/exhaustive-deps

  const accounts = useMemo(() => {
    const list = limits?.accounts ?? []
    return spec.account && !list.includes(spec.account) ? [spec.account, ...list] : list
  }, [limits?.accounts, spec.account])

  const qosList = useMemo(() => {
    const list = limits?.qos ?? []
    return spec.qos && !list.includes(spec.qos) ? [spec.qos, ...list] : list
  }, [limits?.qos, spec.qos])

  const partitions = useMemo(() => {
    const list = limits?.partitions ?? []
    return spec.partition && !list.includes(spec.partition) ? [spec.partition, ...list] : list
  }, [limits?.partitions, spec.partition])

  const sameAsk = limits?.asked === askedKey(profileForLimits)
  const refused = sameAsk ? limits?.qos_refused : ''
  const qosNote = sameAsk && !refused ? limits?.qos_note : ''
  const gpuOnlyWarn = sameAsk && limits?.needs_gpu && !spec.gpus

  const nameValid = isValidScriptName(scriptName)
  const targetPath = joinRemotePath(folder, scriptName)
  const canSubmit = nameValid && !!script.trim() && !submitting

  async function submit() {
    if (!canSubmit) return
    setSubmitting(true)
    setError('')
    try {
      const r = await call<{ job_id: string; path: string }>('jobs.submit_script', {
        cluster: cluster.id,
        folder: folder.trim() || '~',
        name: scriptName.trim(),
        script,
      })
      onClose()
      onSubmitted(r.job_id, r.path)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <>
      <EDialog title={t('clusters.jobs.composer.title', { name: shortName(cluster) })} icon={FileCode2} width={960}
        onClose={onClose}
        actions={<>
          <span className="min-w-0 flex-1 self-center truncate text-xs text-dim" title={targetPath}>
            {t('clusters.jobs.composer.saveHint', { path: targetPath, cluster: shortName(cluster) })}
          </span>
          <EButton onClick={onClose} disabled={submitting}>{t('common.cancel')}</EButton>
          <EButton kind="primary" disabled={!canSubmit} onClick={() => void submit()}>
            {submitting ? <Spinner /> : <Send size={15} />}
            {t(submitting ? 'clusters.jobs.composer.submitting' : 'clusters.jobs.composer.submit')}
          </EButton>
        </>}>
        <div className="grid grid-cols-1 gap-5 px-5 pb-2 md:grid-cols-[minmax(0,360px)_minmax(0,1fr)]">
          {/* Left: structured Slurm fields */}
          <div className="flex flex-col gap-3">
            <div>
              <span className={LABEL}>{t('clusters.jobs.composer.location')}</span>
              <div className="flex items-center gap-1.5">
                <input value={folder} onChange={(e) => setFolder(e.target.value)} spellCheck={false}
                  aria-label={t('clusters.jobs.composer.location')} placeholder="~" className={`min-w-0 flex-1 font-mono ${INPUT}`} />
                <button type="button" onClick={() => setPickingFolder(true)}
                  className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg border border-line-strong bg-window px-2.5 text-sm font-medium hover:bg-hover active:bg-pressed">
                  <FolderOpen size={15} className="text-dim" />{t('clusters.jobs.composer.browse')}
                </button>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2.5">
              <label className="block">
                <span className={LABEL}>{t('clusters.jobs.composer.scriptName')}</span>
                <input value={scriptName} onChange={(e) => { setError(''); setScriptName(e.target.value) }}
                  spellCheck={false} placeholder="job.sh"
                  className={`font-mono ${INPUT} ${!nameValid && scriptName ? 'border-bad' : ''}`} />
              </label>
              <label className="block">
                <span className={LABEL}>{t('clusters.jobs.composer.jobName')}</span>
                <input value={spec.jobName} onChange={(e) => updateSpec({ jobName: e.target.value })}
                  spellCheck={false} placeholder="job" className={INPUT} />
              </label>
            </div>
            {!nameValid && <p className="-mt-1.5 text-xs text-bad">{t('clusters.jobs.composer.badScriptName')}</p>}

            <label className="block">
              <span className={LABEL}>{t('clusters.jobs.composer.account')}</span>
              {accounts.length > 0 ? (
                <select value={spec.account} onChange={(e) => updateSpec({ account: e.target.value })} className={SELECT}>
                  <option value="">{limits?.default_account
                    ? t('clusters.jobs.composer.defaultNamed', { name: limits.default_account })
                    : t('clusters.jobs.composer.clusterDefault')}</option>
                  {accounts.map((a) => <option key={a} value={a}>{a}</option>)}
                </select>
              ) : (
                <input value={spec.account} onChange={(e) => updateSpec({ account: e.target.value })}
                  spellCheck={false} placeholder={t('clusters.jobs.composer.clusterDefault')} className={INPUT} />
              )}
            </label>

            <div className="grid grid-cols-2 gap-2.5">
              <label className="block">
                <span className={LABEL}>{t('clusters.jobs.composer.qos')}</span>
                {qosList.length > 0 ? (
                  <select value={spec.qos} onChange={(e) => updateSpec({ qos: e.target.value })} className={SELECT}>
                    <option value="">{limits?.default_qos
                      ? t('clusters.jobs.composer.defaultNamed', { name: priorityName(limits.default_qos) })
                      : t('clusters.jobs.composer.clusterDefault')}</option>
                    {qosList.map((q) => {
                      const friendly = priorityName(q)
                      return <option key={q} value={q}>{friendly !== q ? `${friendly} (${q})` : q}</option>
                    })}
                  </select>
                ) : (
                  <input value={spec.qos} onChange={(e) => updateSpec({ qos: e.target.value })}
                    spellCheck={false} placeholder={t('clusters.jobs.composer.clusterDefault')} className={INPUT} />
                )}
              </label>
              <label className="block">
                <span className={LABEL}>{t('clusters.jobs.composer.partition')}</span>
                {partitions.length > 0 ? (
                  <select value={spec.partition} onChange={(e) => updateSpec({ partition: e.target.value })} className={SELECT}>
                    <option value="">{limits?.default_partition
                      ? t('clusters.jobs.composer.defaultNamed', { name: limits.default_partition })
                      : t('clusters.jobs.composer.clusterDefault')}</option>
                    {partitions.map((p) => <option key={p} value={p}>{p}</option>)}
                  </select>
                ) : (
                  <input value={spec.partition} onChange={(e) => updateSpec({ partition: e.target.value })}
                    spellCheck={false} placeholder={t('clusters.jobs.composer.clusterDefault')} className={INPUT} />
                )}
              </label>
            </div>

            {refused && <p role="alert" className="-mt-1 text-xs font-medium text-bad">
              {t('clusters.node.fields.refused', { why: refused })}</p>}
            {qosNote && <p className="-mt-1 text-xs text-dim">{qosNote}</p>}
            {gpuOnlyWarn && <p role="alert" className="-mt-1 text-xs font-medium text-bad">
              {t('clusters.node.fields.gpuQueueOnly', { queue: spec.partition })}</p>}

            <div>
              <div className="mb-1 flex items-baseline justify-between gap-2">
                <span className="text-xs font-medium text-dim">{t('clusters.jobs.composer.walltime')}</span>
                {limits?.longest ? <span className="text-xs text-dim">
                  {t('clusters.jobs.composer.maxHint', { max: human(limits.longest) })}</span> : null}
              </div>
              <div className="grid grid-cols-2 gap-2.5">
                <label className="flex items-center gap-1.5">
                  <input type="number" min={0} max={720} value={spec.hours}
                    onChange={(e) => updateSpec({ hours: Math.max(0, parseInt(e.target.value, 10) || 0) })}
                    aria-label={t('clusters.jobs.composer.hours')} className={`tabular-nums ${INPUT}`} />
                  <span className="shrink-0 text-xs text-dim">{t('clusters.jobs.composer.hoursUnit')}</span>
                </label>
                <label className="flex items-center gap-1.5">
                  <input type="number" min={0} max={59} value={spec.minutes}
                    onChange={(e) => updateSpec({ minutes: Math.min(59, Math.max(0, parseInt(e.target.value, 10) || 0)) })}
                    aria-label={t('clusters.jobs.composer.minutes')} className={`tabular-nums ${INPUT}`} />
                  <span className="shrink-0 text-xs text-dim">{t('clusters.jobs.composer.minutesUnit')}</span>
                </label>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2.5">
              <label className="block">
                <div className="mb-1 flex items-baseline justify-between gap-1">
                  <span className="text-xs font-medium text-dim">{t('clusters.jobs.composer.cores')}</span>
                  {limits?.cores ? <span className="text-xs text-dim">≤ {limits.cores}</span> : null}
                </div>
                <input type="number" min={1} max={limits?.cores ?? undefined} value={spec.cpus}
                  onChange={(e) => updateSpec({ cpus: Math.max(1, parseInt(e.target.value, 10) || 1) })}
                  className={`tabular-nums ${INPUT}`} />
              </label>
              <label className="block">
                <div className="mb-1 flex items-baseline justify-between gap-1">
                  <span className="text-xs font-medium text-dim">{t('clusters.jobs.composer.memoryGb')}</span>
                  {limits?.memory_gb ? <span className="text-xs text-dim">≤ {limits.memory_gb}</span> : null}
                </div>
                <input type="number" min={1} max={limits?.memory_gb ?? undefined} value={spec.memGb}
                  onChange={(e) => updateSpec({ memGb: Math.max(1, parseInt(e.target.value, 10) || 1) })}
                  className={`tabular-nums ${INPUT}`} />
              </label>
            </div>

            <button type="button" onClick={() => setAdvanced(!advanced)} aria-expanded={advanced}
              className="flex w-fit items-center gap-1.5 rounded-md py-1 text-sm font-medium text-dim hover:text-text">
              <ChevronDown size={15} className={`transition-transform ${advanced ? 'rotate-180' : ''}`} />
              {t('clusters.jobs.composer.advanced')}
            </button>

            {advanced && (
              <div className="flex flex-col gap-3 rounded-xl border border-line bg-soft/45 p-3">
                <div className="grid grid-cols-2 gap-2.5">
                  <label className="block">
                    <span className={LABEL}>{t('clusters.jobs.composer.gpus')}</span>
                    <input type="number" min={0} max={16} value={spec.gpus}
                      onChange={(e) => updateSpec({ gpus: Math.max(0, parseInt(e.target.value, 10) || 0) })}
                      className={`tabular-nums ${INPUT}`} />
                  </label>
                  <label className="block">
                    <span className={LABEL}>{t('clusters.jobs.composer.gpuType')}</span>
                    {gpus.length > 0 ? (
                      <select value={spec.gpuType} disabled={!spec.gpus}
                        onChange={(e) => updateSpec({ gpuType: e.target.value })}
                        className={`${SELECT} disabled:opacity-50`}>
                        <option value="">{t('clusters.jobs.composer.anyGpu')}</option>
                        {gpus.map((g) => <option key={g.type} value={g.type}>{gpuName(g)}</option>)}
                      </select>
                    ) : (
                      <input value={spec.gpuType} disabled={!spec.gpus}
                        onChange={(e) => updateSpec({ gpuType: e.target.value })} spellCheck={false}
                        placeholder={t('clusters.jobs.composer.anyGpu')} className={`${INPUT} disabled:opacity-50`} />
                    )}
                  </label>
                </div>

                <label className="block">
                  <span className={LABEL}>{t('clusters.jobs.composer.nodes')}</span>
                  <input type="number" min={1} max={128} value={spec.nodes}
                    onChange={(e) => updateSpec({ nodes: Math.max(1, parseInt(e.target.value, 10) || 1) })}
                    className={`tabular-nums ${INPUT}`} />
                </label>

                <div className="grid grid-cols-2 gap-2.5">
                  <label className="block">
                    <span className={LABEL}>{t('clusters.jobs.composer.outputFile')}</span>
                    <input value={spec.output} onChange={(e) => updateSpec({ output: e.target.value })}
                      spellCheck={false} placeholder="%x.%j.out" className={`font-mono ${INPUT}`} />
                  </label>
                  <label className="block">
                    <span className={LABEL}>{t('clusters.jobs.composer.errorFile')}</span>
                    <input value={spec.error} onChange={(e) => updateSpec({ error: e.target.value })}
                      spellCheck={false} placeholder="%x.%j.err" className={`font-mono ${INPUT}`} />
                  </label>
                </div>

                <div className="grid grid-cols-2 gap-2.5">
                  <label className="block">
                    <span className={LABEL}>{t('clusters.jobs.composer.mailUser')}</span>
                    <input type="email" value={spec.mailUser} onChange={(e) => updateSpec({ mailUser: e.target.value })}
                      placeholder="you@university.edu" className={INPUT} />
                  </label>
                  <label className="block">
                    <span className={LABEL}>{t('clusters.jobs.composer.mailType')}</span>
                    <select value={spec.mailType} disabled={!spec.mailUser.trim()}
                      onChange={(e) => updateSpec({ mailType: e.target.value })}
                      className={`${SELECT} disabled:opacity-50`}>
                      {MAIL_TYPES().map(([v, label]) => <option key={v} value={v}>{label}</option>)}
                    </select>
                  </label>
                </div>

                <label className="block">
                  <span className={LABEL}>{t('clusters.jobs.composer.extra')}</span>
                  <textarea rows={2} value={spec.extra} onChange={(e) => updateSpec({ extra: e.target.value })}
                    spellCheck={false} placeholder="--constraint=intel"
                    className={`py-2 font-mono text-xs ${BOX}`} />
                </label>
              </div>
            )}
          </div>

          {/* Right: live-editable script content */}
          <div className="flex min-h-[380px] flex-col">
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <label htmlFor="job-composer-script" className="text-xs font-medium text-dim">
                {t('clusters.jobs.composer.scriptContent')}
              </label>
              <button type="button"
                onClick={() => copyText(script).then(() => toast(t('common.copied'))).catch((e: Error) => toast(e.message))}
                className="inline-flex h-7 items-center gap-1 rounded-md border border-line-strong px-2 text-xs text-dim hover:bg-hover hover:text-text">
                <Copy size={12} />{t('common.copy')}
              </button>
            </div>
            <textarea id="job-composer-script" value={script} onChange={(e) => { setError(''); setScript(e.target.value) }}
              spellCheck={false}
              className="min-h-[360px] flex-1 resize-y rounded-xl border border-line-strong bg-soft/60 p-3.5 font-mono text-[13px] leading-5 outline-none focus:border-accent focus:ring-1 focus:ring-accent" />
            {error && <p role="alert" className="mt-2 text-sm text-bad select-text">{error}</p>}
          </div>
        </div>
      </EDialog>

      {pickingFolder && (
        <FolderPicker cluster={{ id: cluster.id, name: cluster.name, connected: true }} start={folder || '~'}
          onPick={(picked) => setFolder(picked)} onClose={() => setPickingFolder(false)} />
      )}
    </>
  )
}
