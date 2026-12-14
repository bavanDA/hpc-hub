// A server you added yourself (Add a server): no VPN, no Duo, signed in with a key. One without Slurm has no node
// to ask for and no jobs, usage, backup or schedules; Terminal, Files, Code and Agents run on the server itself.
import { t } from '../../i18n'
import { cores, memoryGb, type Cluster, type Machine, type Session } from '../../types/clusters'

export const isServer = (c?: Pick<Cluster, 'kind'> | null) => c?.kind === 'server'

/** A server that doesn't run Slurm: what the sign-in found while connected, else what Check found. */
export function noSlurm(c?: Pick<Cluster, 'kind' | 'slurm'> | null, s?: Pick<Session, 'connected' | 'slurm'>) {
  if (!c || !isServer(c)) return false
  const runs = s?.connected && s.slurm !== undefined ? s.slurm : c.slurm
  return !runs
}

/** "2 × A100, L40": the same GPU counted, each kind by its name (never a bare "2 GPUs"). */
/** "A100" for nvidia-smi's "NVIDIA A100-SXM4-80GB": no maker, board or memory. */
export function gpuModel(raw: string) {
  const name = raw.replace(/^(?:NVIDIA|Tesla|GeForce)\s+/gi, '').replace(/^(?:NVIDIA|Tesla|GeForce)\s+/gi, '')
    .replace(/[-\s](?:SXM\d*|PCIe|NVL|HBM\d*e?)\b.*$/i, '').replace(/[-\s]\d+\s?GB\b.*$/i, '').trim()
  return name || raw.trim()
}

export function gpuNames(gpus: string[]) {
  const counts = new Map<string, number>()
  for (const g of gpus) {
    const name = gpuModel(g)
    counts.set(name, (counts.get(name) ?? 0) + 1)
  }
  return [...counts].map(([name, n]) => (n > 1 ? t('backend.compute.gpuCount', { n, name }) : name)).join(', ')
}

/** "32 cores, 125 GB · 2 × A100 · no Slurm"; withOs puts "Ubuntu 24.04" first. */
export function machineLine(m: Machine | null | undefined, slurm: boolean | undefined, withOs = false) {
  const parts: string[] = []
  if (m) {
    if (withOs && m.os) parts.push(m.os)
    parts.push(t('clusters.server.coresMemory', { cores: cores(m.cores), memory: memoryGb(m.mem_gb) }))
    if (m.gpus?.length) parts.push(gpuNames(m.gpus))
  }
  parts.push(t(slurm ? 'clusters.server.slurm' : 'clusters.server.noSlurm'))
  return parts.join(' · ')
}

export type Address = { host: string; user?: string; port?: number }

/** What was pasted into Address: "jdoe@lab.example.edu:2222", "ssh -p 2222 jdoe@lab.example.edu", or a plain host. */
export function parseAddress(raw: string): Address {
  let s = raw.trim().replace(/^ssh\s+/, '')
  let port: number | undefined
  const flag = /(?:^|\s)-p\s*(\d{1,5})(?=\s|$)/.exec(s)
  if (flag) { port = Number(flag[1]); s = (s.slice(0, flag.index) + s.slice(flag.index + flag[0].length)).trim() }
  const m = /^(?:([^@\s]+)@)?(\[[^\]\s]+\]|[^@\s:]+)(?::(\d{1,5}))?$/.exec(s)
  if (!m) return { host: raw.trim() }
  const out: Address = { host: m[2].replace(/^\[|\]$/g, '') }
  if (m[1]) out.user = m[1]
  if (m[3]) port = Number(m[3])
  if (port && port <= 65535) out.port = port
  return out
}
