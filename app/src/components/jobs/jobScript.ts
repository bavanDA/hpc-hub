// Pure Slurm batch script builder and live header synchronization for the Job Composer.

export type JobSpec = {
  jobName: string
  account: string
  qos: string
  partition: string
  hours: number
  minutes: number
  cpus: number
  memGb: number
  nodes: number
  gpus: number
  gpuType: string
  output: string
  error: string
  mailUser: string
  mailType: string
  extra: string
}

export const DEFAULT_BODY = `# Load application environment\n\n\n# Run application commands\n`

const PLAIN = /^[^\s'"\\#]*$/

/** Quote an #SBATCH argument the same way Slurm's sbatch parses it (mirrors hpc_hub/compute/slurm_args.py). */
function directiveArg(arg: string): string {
  if (PLAIN.test(arg)) return arg
  return `"${arg.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`
}

const two = (n: number) => String(n).padStart(2, '0')

/** Format hours + minutes into Slurm walltime (HH:MM:00 or D-HH:MM:00). */
export function formatWalltime(hours: number, mins: number): string {
  const total = Math.max(1, Math.max(0, Math.floor(hours || 0)) * 60 + Math.max(0, Math.floor(mins || 0)))
  const days = Math.floor(total / 1440)
  const rest = total % 1440
  const hm = `${two(Math.floor(rest / 60))}:${two(rest % 60)}:00`
  return days ? `${days}-${hm}` : hm
}

/** Parse a Slurm walltime string ('04:00:00', '1-12:30:00', '30') into total hours + minutes. */
export function parseWalltime(text: string): { hours: number; minutes: number } {
  const m = /^(?:(\d+)-)?(\d+)(?::(\d+))?(?::(\d+))?$/.exec(text.trim())
  if (!m) return { hours: 1, minutes: 0 }
  const days = m[1] !== undefined ? parseInt(m[1], 10) : null
  const a = parseInt(m[2], 10)
  const b = m[3] !== undefined ? parseInt(m[3], 10) : null
  const c = m[4] !== undefined ? parseInt(m[4], 10) : null
  let total: number
  if (days !== null) total = days * 1440 + a * 60 + (b ?? 0) + (c ? 1 : 0)
  else if (c !== null) total = a * 60 + (b ?? 0) + (c ? 1 : 0)
  else if (b !== null) total = a + (b ? 1 : 0)
  else total = a
  const clamped = Math.max(1, total)
  return { hours: Math.floor(clamped / 60), minutes: clamped % 60 }
}

/** Build the shebang + #SBATCH directive lines for a JobSpec. */
export function buildSbatchHeader(spec: JobSpec): string[] {
  const lines = ['#!/bin/bash']
  const push = (flag: string) => lines.push(`#SBATCH ${directiveArg(flag)}`)

  const jobName = spec.jobName.trim()
  if (jobName) push(`--job-name=${jobName}`)
  if (spec.account.trim()) push(`--account=${spec.account.trim()}`)
  if (spec.qos.trim()) push(`--qos=${spec.qos.trim()}`)
  if (spec.partition.trim()) push(`--partition=${spec.partition.trim()}`)

  const nodes = Math.max(1, Math.round(spec.nodes || 1))
  const cpus = Math.max(1, Math.round(spec.cpus || 1))
  const memGb = Math.max(1, Math.round(spec.memGb || 1))

  push(`--nodes=${nodes}`)
  push('--ntasks=1')
  push(`--cpus-per-task=${cpus}`)
  push(`--mem=${memGb}G`)
  push(`--time=${formatWalltime(spec.hours, spec.minutes)}`)

  const gpus = Math.max(0, Math.floor(spec.gpus || 0))
  if (gpus > 0) {
    const gpuType = spec.gpuType.trim()
    push(gpuType ? `--gres=gpu:${gpuType}:${gpus}` : `--gres=gpu:${gpus}`)
  }

  if (spec.output.trim()) push(`--output=${spec.output.trim()}`)
  if (spec.error.trim()) push(`--error=${spec.error.trim()}`)

  if (spec.mailUser.trim()) {
    push(`--mail-user=${spec.mailUser.trim()}`)
    if (spec.mailType.trim()) push(`--mail-type=${spec.mailType.trim()}`)
  }

  for (const raw of spec.extra.split('\n')) {
    const cleaned = raw.trim().replace(/^#SBATCH\s+/i, '').trim()
    if (cleaned) lines.push(`#SBATCH ${cleaned}`)
  }

  return lines
}

/** Build a complete Slurm batch script from spec and body. */
export function buildJobScript(spec: JobSpec, body: string = DEFAULT_BODY): string {
  const header = buildSbatchHeader(spec).join('\n')
  const trimmedBody = body.replace(/\r\n/g, '\n').replace(/^\n+/, '')
  const out = `${header}\n\n${trimmedBody}`
  return out.endsWith('\n') ? out : `${out}\n`
}

/** Replace only the leading shebang + #SBATCH header while keeping all user commands below intact. */
export function syncScriptHeader(currentScript: string, spec: JobSpec): string {
  const lines = currentScript.replace(/\r\n/g, '\n').split('\n')
  let i = 0
  if (lines[0]?.startsWith('#!')) i = 1
  while (i < lines.length) {
    const t = lines[i].trim()
    if (t === '' || /^#SBATCH\b/i.test(t)) { i++; continue }
    break
  }
  const body = lines.slice(i).join('\n')
  return buildJobScript(spec, body.trim() ? body : DEFAULT_BODY)
}

/** Validate a script filename (single filename inside the chosen folder, no path separators). */
export function isValidScriptName(name: string): boolean {
  const s = name.trim()
  return Boolean(s) && s !== '.' && s !== '..' && !/[\\/\0]/.test(s)
}

/** Display path combining Script location and Script name. */
export function joinRemotePath(folder: string, name: string): string {
  const base = (folder.trim() || '~').replace(/\/+$/, '') || '/'
  const file = name.trim()
  if (!file) return base
  return base === '/' ? `/${file}` : `${base}/${file}`
}
